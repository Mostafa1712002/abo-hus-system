#!/usr/bin/env python3
"""Paced dispatcher for catalog shorts (decoupled from catalog_full_worker.py).

catalog_full_worker.py cuts the 3 shorts per MAIN video and ENQUEUES them in
the ``catalog_shorts`` sqlite table (status='pending') instead of posting them
inline. This script is the consumer: a cron runs it every hour and it posts a
small batch (default 3) of the oldest pending shorts to every platform, paced
across the day so we never burst-post and stay under Instagram's ~25 posts/24h
Content-Publishing cap.

For ONE short it replicates the EXACT per-platform sequence + metadata of the
live pipeline's ``src.pipeline._upload_shorts_for_video`` (reusing its helpers
verbatim), namely:
  1. YouTube Short  — upload_short(...) with parent-URL-first description so
     YouTube renders the parent chip; then link_short_to_main + short thumbnail.
  2. Facebook Reel  — pipeline._publish_short_to_fb_reel (brand hashtags, teaser).
  3. Instagram Reel — pipeline._publish_short_to_ig_reel — BUT gated by a daily
     cap: if >=24 IG reels were posted in the last 24h we SKIP IG (mark
     ig_attempted=1, leave ig_reel_id NULL) and still do YT+FB+TG.
  4. Telegram       — pipeline._publish_short_to_telegram.

Per-platform failures are caught and logged, never abort the whole short
(mirrors _upload_shorts_for_video). A short is marked 'posted' once at least
YouTube succeeds (the file is then deleted). If nothing posts it's marked
'failed' and the file is kept for a later retry.

Cut on post (config shorts.cut_on_post): rows with cut_on_post=1 have no mp4. The
dispatcher downloads the parent lecture (our re-upload once public/unlisted, shifted by
the intro offset; else the source video), cuts the clip with cut_clip and the stored
settings, reviews it, posts it as above and removes everything it downloaded. Download or
cut failures stay pending with cut_attempts+1 and become 'failed' after 3; a parent that
can't be pulled yet is skipped without an attempt, and when YouTube blocks this server's
downloads ("Sign in to confirm you're not a bot") cutting stops for the run, also without one.

Usage:
  python scripts/shorts_dispatcher.py --limit 3
  python scripts/shorts_dispatcher.py --dry-run
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import subprocess
import sqlite3
import sys
from pathlib import Path

# ABUHAFS_ROOT / ABUHAFS_DB only exist for local tests; the server uses the defaults.
ROOT = Path(os.environ.get("ABUHAFS_ROOT", "/opt/abuhafs/youtube-auto-uploader"))
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from src import controls
from src.config import Config
from src import pipeline as P  # reuse _publish_* / _build_* / link_short_to_main
from src.youtube_uploader import (
    get_youtube_service,
    upload_short,
    set_thumbnail,
    add_video_to_playlist,
)
from src.shorts_cutter import add_cut_on_post_columns, cut_clip, srt_window

DB = Path(os.environ.get("ABUHAFS_DB", str(ROOT / "data" / "abuhafs.db")))
MAX_CUT_ATTEMPTS = 3         # cut-on-post: download/cut failures before a short is 'failed'
POOL_FACTOR = 5               # review this many times --limit, post the best
IG_DAILY_CAP = 24            # IG Content Publishing API caps ~25 posts / 24h
YT_SHORT_QUOTA = 1600        # ~ per short upload (insert)
DAILY_BUDGET = 100000        # YT quota/day (raised 2026-06-19) — not tight

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("shorts_dispatcher")


# ---------------------------------------------------------------------------
def ensure_shorts_table(con: sqlite3.Connection) -> None:
    """Create the catalog_shorts queue table if missing (idempotent)."""
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS catalog_shorts (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            parent_catalog_id INTEGER,
            parent_yt_id      TEXT,
            parent_url        TEXT,
            series            TEXT,
            next_teaser       TEXT,
            clip_index        INTEGER,
            mp4_path          TEXT,
            thumb_path        TEXT,
            title             TEXT,
            description       TEXT,
            hook              TEXT,
            tags_json         TEXT,
            status            TEXT DEFAULT 'pending',
            yt_short_id       TEXT,
            fb_reel_id        TEXT,
            ig_reel_id        TEXT,
            tg_msg_id         INTEGER,
            ig_attempted      INTEGER DEFAULT 0,
            last_error        TEXT,
            created_at        TEXT,
            posted_at         TEXT
        );
        CREATE INDEX IF NOT EXISTS ix_catalog_shorts_status ON catalog_shorts(status);
        CREATE INDEX IF NOT EXISTS ix_catalog_shorts_posted_at ON catalog_shorts(posted_at);
        """
    )
    for ddl in ("ALTER TABLE catalog_shorts ADD COLUMN review_verdict TEXT",
                "ALTER TABLE catalog_shorts ADD COLUMN review_score REAL",
                "ALTER TABLE catalog_shorts ADD COLUMN review_json TEXT"):
        try:
            con.execute(ddl)
        except sqlite3.OperationalError:
            pass          # column already there
    con.commit()
    add_cut_on_post_columns(con)


def review_short(row) -> dict:
    """Score a queued clip before posting. Falls back to 'near' when unreviewable."""
    mp4 = Path(row["mp4_path"] or "")
    if not mp4.exists():
        return {"verdict": "under", "score": 0.0, "notes": ["mp4 missing"]}
    words = mp4.with_suffix("").parent / f"{mp4.stem}.words.json"
    if not words.exists():
        # cut before word captions existed - no alignment data to judge it by
        return {"verdict": "near", "score": 6.0, "notes": ["no words.json (pre-caption cut)"]}
    try:
        out = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "review_short.py"), str(mp4), str(words)],
            capture_output=True, text=True, timeout=300, check=True)
        return json.loads(out.stdout)
    except Exception as e:
        return {"verdict": "near", "score": 6.0, "notes": [f"review failed: {e}"]}


def ig_posts_last_24h(con: sqlite3.Connection) -> int:
    """Count IG reels actually posted in the last 24h (ig_reel_id set + recent).

    Uses sqlite datetime math against posted_at (stored as datetime('now')).
    """
    row = con.execute(
        "SELECT COUNT(*) FROM catalog_shorts "
        "WHERE ig_reel_id IS NOT NULL "
        "AND posted_at IS NOT NULL "
        "AND posted_at >= datetime('now', '-24 hours')"
    ).fetchone()
    return int(row[0]) if row else 0


def _safe_unlink(p) -> None:
    try:
        if p and Path(p).exists():
            Path(p).unlink()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# cut on post: a row with cut_on_post=1 has no mp4 yet; cut it right before posting.
# ---------------------------------------------------------------------------
class SkipShort(Exception):
    """Not cuttable this run (parent not pullable yet) - no attempt counted."""


class DiskLow(Exception):
    """Free disk under the floor - stop materialising for this run."""


class DownloadsBlocked(Exception):
    """YouTube refuses this server's downloads right now - stop materialising for this run."""


# YouTube asking the server to prove itself ("Sign in to confirm you're not a bot"). It comes and goes
# with the proxy's exit address and is not the short's fault. A private or age-gated video says
# "Sign in" too, with the same cookies hint after it, so only the bot wording counts.
BLOCKED_MARKS = ("not a bot",)


def _is_cut_on_post(row) -> bool:
    return bool(row["cut_on_post"]) and not row["mp4_path"]


def _privacy(youtube, video_id: str) -> str:
    items = youtube.videos().list(part="status", id=video_id).execute().get("items") or []
    return (items[0].get("status") or {}).get("privacyStatus", "") if items else ""


def pick_copy(youtube, parent, intro_offset, cache: dict):
    """(video id, seconds to add to clip times) of the lecture copy to download.

    Our re-upload is the very file the clip was planned on plus the intro, so it wins once
    it is public/unlisted. The source id only works for lectures that came from YouTube
    (local-archive rows have no downloadable source). Raises SkipShort otherwise.
    """
    re_id = (parent["reupload_yt_id"] or "").strip()
    if re_id and intro_offset is not None:
        if re_id not in cache:
            try:
                cache[re_id] = _privacy(youtube, re_id)
            except Exception as e:   # API hiccup: try again next run, don't burn an attempt
                raise SkipShort(f"privacy check of {re_id} failed: {e}")
        if cache[re_id] in ("public", "unlisted"):
            return re_id, float(intro_offset)
    src = (parent["youtube_id"] or "").strip()
    if src and parent["download_quality"] != "local" and not src.startswith("L-"):
        return src, 0.0
    if re_id and intro_offset is None:
        raise RuntimeError(f"intro offset of re-upload {re_id} unknown and no source copy")
    raise SkipShort(f"parent {re_id or src} not pullable yet "
                    f"(re-upload {cache.get(re_id) or 'unknown'}, no source copy)")


def materialise(cfg: Config, youtube, con: sqlite3.Connection, row, work: Path,
                cache: dict) -> Path:
    """Download the parent lecture into `work` and cut this short there. Returns the mp4.

    The caller removes `work` in a finally, so partial downloads never stay behind.
    """
    from catalog_download_worker import loader_download
    sc = cfg.shorts
    floor = float(sc.get("materialize_min_free_gb", 5))
    work.parent.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(str(work.parent)).free / 1024 ** 3
    if free < floor:
        raise DiskLow(f"free disk {free:.1f} GB < {floor} GB floor")
    parent = con.execute("SELECT * FROM catalog_videos WHERE id=?",
                         (row["parent_catalog_id"],)).fetchone()
    if parent is None:
        raise RuntimeError(f"parent catalog row {row['parent_catalog_id']} missing")
    vid, off = pick_copy(youtube, parent, row["intro_offset"], cache)
    st = json.loads(row["cut_settings_json"] or "{}")
    shutil.rmtree(work, ignore_errors=True)   # leftovers of a killed run: yt-dlp would trust a half file
    work.mkdir(parents=True)
    lecture = work / f"{vid}.mp4"
    log.info("cut-on-post id=%s: downloading %s (offset %.2fs)", row["id"], vid, off)
    try:
        loader_download(vid, lecture, "720")
    except Exception as e:
        if any(mark in str(e) for mark in BLOCKED_MARKS):
            raise DownloadsBlocked(f"YouTube blocked the download of {vid}: {str(e)[-120:]}")
        raise
    srt = work / "clip.srt"
    srt.write_text(srt_window(row["clip_srt"] or "", row["clip_start"], row["clip_end"], off),
                   encoding="utf-8")
    base = parent["youtube_id"] or vid
    return cut_clip(
        video_path=lecture,
        output_path=work / f"{base}_short_{int(row['clip_index'] or 1):02d}.mp4",
        start_seconds=float(row["clip_start"]) + off,
        end_seconds=float(row["clip_end"]) + off,
        aspect=st.get("output_aspect", "9:16"),
        burn_subtitles=st.get("burn_subtitles", False),
        srt_path=srt,
        subtitle_font_size=st.get("subtitle_font_size", 48),
        word_level_captions=st.get("word_level_captions", False),
        caption_font_name=st.get("caption_font_name", "Noto Sans Arabic"),
    )


def record_cut_failure(con: sqlite3.Connection, row, err: Exception) -> None:
    n = int(row["cut_attempts"] or 0) + 1
    status = "failed" if n >= MAX_CUT_ATTEMPTS else "pending"
    con.execute("UPDATE catalog_shorts SET cut_attempts=?, status=?, last_error=? WHERE id=?",
                (n, status, f"cut-on-post attempt {n}: {err}"[:300], row["id"]))
    con.commit()
    log.error("✗ cut-on-post id=%s attempt %d/%d (%s): %s", row["id"], n, MAX_CUT_ATTEMPTS,
              status, str(err)[:200])


# ---------------------------------------------------------------------------
def post_one_short(cfg: Config, youtube, con: sqlite3.Connection, row,
                   *, ig_allowed: bool) -> dict:
    """Post one queued short to all platforms. Returns the produced ids.

    Replicates pipeline._upload_shorts_for_video for a SINGLE short. Per-platform
    errors are caught/logged; a per-platform failure never aborts the short.
    """
    yt_cfg = cfg.youtube
    branding = cfg.channel_branding
    speaker = branding.get("speaker_title", "فضيلة الشيخ أبو حفص بن العربي الأثري")
    channel_name = branding.get("channel_name", "نقال الخير")

    short_path = Path(row["mp4_path"])
    series = (row["series"] or "").strip()
    parent_url = (row["parent_url"] or "").strip()
    parent_yt_id = (row["parent_yt_id"] or "").strip()
    if not parent_yt_id and row["parent_catalog_id"]:     # the lecture may have been published after the film was queued
        lesson = con.execute("SELECT reupload_yt_id FROM catalog_videos WHERE id=? AND process_status='uploaded'",
                             (row["parent_catalog_id"],)).fetchone()
        if lesson and lesson[0]:
            parent_yt_id, parent_url = lesson[0], f"https://youtu.be/{lesson[0]}"
    next_teaser = (row["next_teaser"] or "").strip()
    idx = row["clip_index"]

    clip_desc = (row["description"] or "").strip()
    if not clip_desc:
        series_part = f" من سلسلة {series}" if series else ""
        clip_desc = (
            f"{(row['title'] or '').strip()} — مقطع مختار{series_part}\n"
            f"لمشاهدة المحاضرة كاملةً يُرجى متابعة الرابط في الأسفل."
        )

    out = {"yt": None, "fb": None, "ig": None, "tg": None, "ig_attempted": 0}

    if not short_path.exists():
        raise FileNotFoundError(f"short mp4 missing: {short_path}")

    # ===== 1) YouTube Short ==============================================
    # title (leave room for " #Shorts")
    raw_title = (row["title"] or "").strip()
    short_title = raw_title[:90].rstrip()

    description_parts = [
        *([f"شاهد المحاضرة كاملة: {parent_url}", ""] if parent_url else []),
        clip_desc,
        "",
        f"قناة {channel_name} — {speaker}",
    ]
    if series:
        description_parts.append(f"السلسلة: {series}")
    full_description = "\n".join(description_parts)

    try:
        clip_tags = json.loads(row["tags_json"] or "[]")
    except Exception:
        clip_tags = []
    default_tags = list(yt_cfg.get("default_tags", []) or [])
    if not clip_tags:
        clip_tags = default_tags[:8]
    merged = P.normalize_tags(clip_tags + default_tags, max_count=30)

    short_id = upload_short(
        youtube=youtube,
        file_path=short_path,
        title=short_title,
        description=full_description,
        tags=merged,
        privacy="public",
        publish_at=None,
        category_id=yt_cfg.get("default_category_id", "27"),
        made_for_kids=yt_cfg.get("made_for_kids", False),
    )
    out["yt"] = short_id
    log.info("✓ YouTube Short #%s: %s", idx, short_id)

    # link short to main (description chip already set; add owner comment)
    if parent_yt_id:
        try:
            link_result = P.link_short_to_main(
                youtube, short_id=short_id, main_id=parent_yt_id, add_comment=True,
            )
            log.info("✓ link_short_to_main #%s: desc_updated=%s comment=%s", idx,
                     link_result.get("description_updated"),
                     "yes" if link_result.get("comment_id") else "no")
        except Exception as e:
            log.warning("link short to main #%s failed: %s", idx, e)

    # custom short thumbnail (logo only, no text)
    try:
        logo_path = cfg.thumbnail.get("logo_path", "") if hasattr(cfg, "thumbnail") else ""
        if not logo_path:
            logo_path = str(cfg.project_root / "assets" / "logo.png")
        else:
            lp = Path(logo_path)
            if not lp.is_absolute():
                logo_path = str(cfg.project_root / lp)
        own = Path(row["thumb_path"] or "")
        if (row["priority"] or 0) >= 1 and own.is_file():     # a hand-made film comes with its picture
            short_thumb_path = own
        else:
            short_thumb_path = Path(short_path).with_suffix(".jpg")
            P.make_short_thumbnail(
                short_video_path=short_path,
                output_path=short_thumb_path,
                logo_path=logo_path,
            )
        set_thumbnail(youtube, short_id, short_thumb_path)
        log.info("✓ short thumbnail #%s uploaded", idx)
    except Exception as e:
        log.warning("short thumbnail #%s failed: %s", idx, e)

    # add short to the series playlist if we know it (best-effort, same as inline)
    playlist_id = P._PLAYLIST_CACHE.get(series, "") if series else ""
    if playlist_id:
        try:
            add_video_to_playlist(youtube, short_id, playlist_id)
        except Exception as e:
            log.warning("playlist add #%s failed: %s", idx, e)

    # ===== 2) Facebook Reel ==============================================
    try:
        fb_id = P._publish_short_to_fb_reel(
            cfg=cfg, short_path=short_path, short_description=clip_desc,
            series=series, next_video_teaser=next_teaser,
        )
        out["fb"] = fb_id
    except Exception as e:
        log.warning("FB Reel #%s failed: %s", idx, e)

    # ===== 3) Instagram Reel (gated by daily cap) ========================
    if ig_allowed:
        try:
            ig_caption = P._build_reel_caption(base_text=clip_desc, parent_url=parent_url)
            ig_id = P._publish_short_to_ig_reel(cfg=cfg, short_path=short_path, caption=ig_caption)
            out["ig"] = ig_id
            out["ig_attempted"] = 1
        except Exception as e:
            out["ig_attempted"] = 1
            log.warning("IG Reel #%s failed: %s", idx, e)
    else:
        out["ig_attempted"] = 1
        log.info("⏭ IG skipped for short #%s — daily IG cap reached", idx)

    # ===== 4) Telegram ===================================================
    try:
        tg_caption = P._build_telegram_caption(
            base_text=clip_desc, parent_url=parent_url, is_short=True,
        )
        tg_msg_id = P._publish_short_to_telegram(cfg=cfg, short_path=short_path, caption=tg_caption)
        out["tg"] = tg_msg_id
    except Exception as e:
        log.warning("Telegram short #%s failed: %s", idx, e)

    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=3, help="max shorts to post this run")
    ap.add_argument("--short-id", type=int, default=0,
                    help="only this pending short (first supervised cut-on-post run)")
    ap.add_argument("--min-priority", type=int, default=0,
                    help="only shorts with at least this priority (1 = hand-made clips only)")
    ap.add_argument("--slot", type=int, default=0,
                    help="which of the day's film runs this is; it exits when the dashboard asks for fewer")
    ap.add_argument("--dry-run", action="store_true",
                    help="list what WOULD be posted (incl. IG-cap decision), no posting")
    args = ap.parse_args()

    cfg = Config(str(ROOT / "config.json"))

    con = sqlite3.connect(str(DB))
    con.row_factory = sqlite3.Row
    ensure_shorts_table(con)
    if args.slot > controls.per_day(con):
        print(f"slot {args.slot} is off: {controls.per_day(con)} a day")
        con.close()
        return
    films_paused = not args.short_id and controls.paused(con, "motion")
    cuts_paused = not args.short_id and controls.paused(con, "clips")
    if films_paused if args.min_priority > 0 else cuts_paused:
        print("paused on the dashboard")
        con.close()
        return

    # Review a pool, then post the best of it. Posting the oldest N unseen was how a clip
    # with captions that do not match its audio went out like any other.
    pending = con.execute(
        "SELECT * FROM catalog_shorts WHERE status='pending' "
        "AND priority>=? ORDER BY priority DESC, created_at ASC, id ASC",
        (args.min_priority,)).fetchall()
    if args.short_id:
        pending = [r for r in pending if r["id"] == args.short_id]
    if films_paused:      # the automatic run takes hand-made clips first: leave them while they are paused
        pending = [r for r in pending if not r["priority"]]
    pool_n = int(args.limit) * POOL_FACTOR
    pool = [r for r in pending if not _is_cut_on_post(r)][:pool_n]
    # cut-on-post rows have no file to review yet: they are reviewed right after the cut.
    # 6.0 is what review_short gives a clip without words.json, so ordering stays as today.
    uncut = [r for r in pending if _is_cut_on_post(r)]

    scored = []
    for r in pool:
        if r["priority"]:       # already checked by a person; the review only knows our own cuts
            scored.append((10.0, r))
            continue
        rv = review_short(r)
        con.execute("UPDATE catalog_shorts SET review_verdict=?, review_score=?, review_json=? "
                    "WHERE id=?",
                    (rv.get("verdict"), rv.get("score"), json.dumps(rv, ensure_ascii=False), r["id"]))
        if rv.get("verdict") == "under":
            con.execute("UPDATE catalog_shorts SET status='rejected' WHERE id=?", (r["id"],))
            print(f"  ✗ rejected id={r['id']} score={rv.get('score')} {rv.get('notes')}")
            continue
        scored.append((rv.get("score", 0.0), r))
    con.commit()
    scored += [(6.0, r) for r in uncut]

    # equal scores go in queue order, pre-cut and cut-on-post alike, so a short converted to
    # cut-on-post (scripts/convert_precut_shorts.py) keeps its place instead of waiting behind
    # every newer pre-cut one
    # priority wins over any score; hand-made clips go in queue order, their order was chosen by a person
    scored.sort(key=lambda x: (-x[1]["priority"], 0 if x[1]["priority"] else -x[0],
                               x[1]["created_at"] or "", x[1]["id"]))
    if scored:
        print("  reviewed pool: " + ", ".join(
            f"id={r['id']}:{s}" for s, r in scored[:pool_n] if not _is_cut_on_post(r))
            + (f"  | cut-on-post waiting: {len(uncut)}" if uncut else ""))

    ig_used = ig_posts_last_24h(con)
    ig_budget = max(0, IG_DAILY_CAP - ig_used)
    print(f"pending picked: {min(len(scored), int(args.limit))}  |  IG posted last 24h: {ig_used}/{IG_DAILY_CAP}  "
          f"(remaining IG slots this window: {ig_budget})")

    if args.dry_run:
        ig_left = ig_budget
        for _, r in scored[:int(args.limit)]:
            ig_decision = "IG:POST" if ig_left > 0 else "IG:SKIP(cap)"
            if ig_left > 0:
                ig_left -= 1
            if _is_cut_on_post(r):
                state = (f"CUT-ON-POST {r['clip_start']:.1f}-{r['clip_end']:.1f}s "
                         f"offset={r['intro_offset']} attempts={r['cut_attempts']}")
            else:
                state = f"file_exists={bool(r['mp4_path']) and Path(r['mp4_path']).exists()}"
            print(f"  WOULD POST id={r['id']} parent={r['parent_yt_id']} "
                  f"clip#{r['clip_index']} -> YT+FB+TG + {ig_decision}  "
                  f"{state}  title={ (r['title'] or '')[:45]!r }")
        con.close()
        return

    if not scored:
        print("nothing to do")
        con.close()
        return

    youtube = get_youtube_service(
        ROOT / "credentials" / "client_secret.json",
        ROOT / "credentials" / "token.json")

    posted, failed, ig_left, used_quota = run_queue(
        cfg, youtube, con, [r for _, r in scored], limit=int(args.limit), ig_budget=ig_budget)
    print(f"\ndone: posted={posted} failed={failed} ig_slots_left~{ig_left} "
          f"yt_quota_used~{used_quota}")
    con.close()


def run_queue(cfg: Config, youtube, con: sqlite3.Connection, candidates, *,
              limit: int, ig_budget: int):
    """Post up to `limit` shorts from `candidates` (best first).

    Returns (posted, failed, ig slots left, YT quota used).

    A pre-cut short that fails uses up its slot, as before. A cut-on-post short that can't
    be pulled, cut or passes review does not: the next candidate gets the slot.
    """
    work_root = Path(cfg.shorts.get("materialize_dir", "/opt/abuhafs/catalog_shorts/_materialize"))
    max_cuts = int(cfg.shorts.get("materialize_max_per_run", 3))
    privacy_cache: dict = {}
    cuts = 0
    disk_low = False
    ig_left = ig_budget
    used_quota = 0
    posted = failed = 0
    for r in candidates:
        if posted + failed >= limit:
            break
        if used_quota + YT_SHORT_QUOTA > DAILY_BUDGET:
            print(f"  YT budget reached (~{used_quota}), stopping")
            break
        work = None
        try:
            if _is_cut_on_post(r):
                if disk_low or cuts >= max_cuts:
                    continue
                work = work_root / f"short_{r['id']}"
                try:
                    cuts += 1
                    mp4 = materialise(cfg, youtube, con, r, work, privacy_cache)
                except SkipShort as e:
                    cuts -= 1          # nothing downloaded
                    log.info("⏭ cut-on-post id=%s skipped: %s", r["id"], e)
                    continue
                except (DiskLow, DownloadsBlocked) as e:   # no attempt counted: the short waits
                    disk_low = True
                    log.warning("⛔ cut-on-post paused this run: %s", e)
                    continue
                except Exception as e:
                    record_cut_failure(con, r, e)
                    continue
                r = dict(r, mp4_path=str(mp4), thumb_path=str(mp4.with_suffix(".jpg")))
                rv = review_short(r)
                con.execute("UPDATE catalog_shorts SET review_verdict=?, review_score=?, "
                            "review_json=? WHERE id=?",
                            (rv.get("verdict"), rv.get("score"),
                             json.dumps(rv, ensure_ascii=False), r["id"]))
                con.commit()
                if rv.get("verdict") == "under":
                    con.execute("UPDATE catalog_shorts SET status='rejected' WHERE id=?", (r["id"],))
                    con.commit()
                    print(f"  ✗ rejected id={r['id']} score={rv.get('score')} {rv.get('notes')}")
                    continue
            out = post_and_record(cfg, youtube, con, r, ig_allowed=ig_left > 0)
            used_quota += YT_SHORT_QUOTA
            if out.get("yt"):
                posted += 1
            else:
                failed += 1
            if out.get("ig"):
                ig_left -= 1  # consumed one IG slot
        finally:
            if work is not None:
                shutil.rmtree(work, ignore_errors=True)   # clip, lecture, captions, partials
    return posted, failed, ig_left, used_quota


def post_and_record(cfg: Config, youtube, con: sqlite3.Connection, r, *, ig_allowed: bool) -> dict:
    """Post one short and record the result exactly as before. Returns the produced ids."""
    try:
        out = post_one_short(cfg, youtube, con, r, ig_allowed=ig_allowed)
        if out.get("yt"):
            # success: record ids + posted_at, delete the file
            con.execute(
                "UPDATE catalog_shorts SET status='posted', "
                "yt_short_id=?, fb_reel_id=?, ig_reel_id=?, tg_msg_id=?, "
                "ig_attempted=?, posted_at=datetime('now'), last_error=NULL "
                "WHERE id=?",
                (out["yt"], out["fb"], out["ig"], out["tg"],
                 out["ig_attempted"], r["id"]),
            )
            con.commit()
            _safe_unlink(r["mp4_path"])
            _safe_unlink(r["thumb_path"])
            log.info("✓ POSTED short id=%s (yt=%s fb=%s ig=%s tg=%s)",
                     r["id"], out["yt"], out["fb"], out["ig"], out["tg"])
            return out
        # YT itself didn't return an id — treat as failure, keep file
        con.execute(
            "UPDATE catalog_shorts SET status='failed', "
            "ig_attempted=?, last_error=? WHERE id=?",
            (out["ig_attempted"], "no YouTube id returned", r["id"]),
        )
        con.commit()
        log.error("✗ short id=%s: no YouTube id (kept file)", r["id"])
        return out
    except Exception as e:
        con.execute(
            "UPDATE catalog_shorts SET status='failed', last_error=? WHERE id=?",
            (str(e)[:300], r["id"]),
        )
        con.commit()
        log.error("✗ short id=%s failed: %s", r["id"], str(e)[:160])
    return {}


if __name__ == "__main__":
    main()
