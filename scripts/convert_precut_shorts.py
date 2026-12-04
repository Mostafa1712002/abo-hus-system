#!/usr/bin/env python3
"""Turn pending pre-cut shorts into cut-on-post rows and delete their mp4.

A row is converted only when it is proven that the dispatcher will cut the same clip again:
  - the parent's prepared metadata (<catalog_meta>/<youtube_id>.meta.json) has the clip
    whose index is in the file name, its title is the row's title, and its length matches
    the mp4's length within DURATION_TOL;
  - the parent's SRT gives caption blocks for the clip window;
  - the parent can be pulled on the day from its YouTube source (intro_offset stays NULL,
    so pick_copy() downloads the source at offset 0, the file the clip was cut from).
    Local-archive parents need the re-upload and its intro offset, which was never stored
    for them, so they stay pre-cut.
Every value is recovered with the worker's own functions (load_cached_md, fetch_srt,
srt_window, cut_settings).

Dry run is the default. --apply backs up the database first, converts each row in its own
transaction and deletes the files only after the commit; a re-run deletes files left behind
by a crash between the two.

  python scripts/convert_precut_shorts.py                    # report only
  python scripts/convert_precut_shorts.py --apply --limit 10
"""
from __future__ import annotations

import argparse
import collections
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import catalog_full_worker as W
from review_short import _ffprobe_duration
from src.config import Config
from src.shorts_cutter import add_cut_on_post_columns, srt_window

# Measured on the 275 provable server rows: mp4 minus planned length is 0 to +0.026 s.
# 0.1 s is four times that and still far below any real difference between two clips.
DURATION_TOL = 0.1


def _under(path: Path, root: Path) -> bool:
    p, r = path.resolve(), root.resolve()
    return p.is_relative_to(r) and not p.is_relative_to(r / "_materialize")


def _referenced(con, path: str, row_id: int) -> bool:
    return con.execute("SELECT 1 FROM catalog_shorts WHERE id<>? AND (mp4_path=? OR thumb_path=?)",
                       (row_id, path, path)).fetchone() is not None


def prove(cfg, con, row, shorts_dir: Path, cache: dict):
    """(values to store, None) when provable, else (None, reason)."""
    mp4 = Path(row["mp4_path"])
    if not _under(mp4, shorts_dir):
        return None, "mp4 outside the shorts directory"
    if not mp4.exists():
        return None, "mp4 missing on disk"
    parent = con.execute("SELECT * FROM catalog_videos WHERE id=?",
                         (row["parent_catalog_id"],)).fetchone()
    if parent is None:
        return None, "parent catalog row missing"
    src = (parent["youtube_id"] or "").strip()
    if not src or parent["download_quality"] == "local" or src.startswith("L-"):
        return None, "local parent: intro offset of the re-upload unknown"
    try:
        idx = int(mp4.stem.rsplit("_short_", 1)[1])
    except (IndexError, ValueError):
        return None, "clip index not in file name"
    if idx != row["clip_index"]:
        return None, "file name index differs from clip_index"
    if src not in cache:
        cache[src] = W.load_cached_md(src)
    md = cache[src]
    if md is None:
        return None, "no prepared metadata"
    clips = md.important_clips[:cfg.shorts.get("max_clips_per_video", 3)]   # the worker's cap
    if not 1 <= idx <= len(clips):
        return None, "clip index not in metadata"
    clip = clips[idx - 1]
    titles = {(row["title_orig"] if "title_orig" in row.keys() else None) or "", row["title"] or ""}
    if (clip.suggested_short_title or "").strip() not in {t.strip() for t in titles}:
        return None, "metadata clip title differs"
    try:
        dur = _ffprobe_duration(mp4)
    except Exception:
        return None, "mp4 unreadable"
    if abs(dur - (clip.end_seconds - clip.start_seconds)) > DURATION_TOL:
        return None, "duration differs"
    clip_srt = srt_window(W.fetch_srt(src), clip.start_seconds, clip.end_seconds)
    if not clip_srt:
        return None, "no captions for the clip window"
    return {"clip_start": float(clip.start_seconds), "clip_end": float(clip.end_seconds),
            "clip_srt": clip_srt, "intro_offset": None,
            "cut_settings_json": json.dumps(W.cut_settings(cfg), ensure_ascii=False)}, None


def unlink_files(con, row_id: int, paths, shorts_dir: Path) -> int:
    """Delete the given files of a converted row if inside the shorts dir and unused. Bytes freed."""
    freed = 0
    for p in paths:
        if not p:
            continue
        f = Path(p)
        if f.exists() and _under(f, shorts_dir) and not _referenced(con, p, row_id):
            freed += f.stat().st_size
            f.unlink()
            try:
                f.parent.rmdir()        # only succeeds once the parent's folder is empty
            except OSError:
                pass
    return freed


def orphans(con, shorts_dir: Path):
    """Files a crash left behind: the path a converted row's mp4/jpg had, still on disk."""
    found = []
    for r in con.execute(
            "SELECT s.id, s.parent_yt_id, s.clip_index, v.youtube_id FROM catalog_shorts s "
            "JOIN catalog_videos v ON v.id=s.parent_catalog_id "
            "WHERE s.cut_on_post=1 AND s.mp4_path IS NULL"):
        if not r["parent_yt_id"] or not r["youtube_id"]:
            continue
        mp4 = shorts_dir / r["parent_yt_id"] / f"{r['youtube_id']}_short_{int(r['clip_index']):02d}.mp4"
        for f in (mp4, mp4.with_suffix(".jpg")):
            if f.exists() and not _referenced(con, str(f), r["id"]):
                found.append((r["id"], str(f)))
    return found


def backup(db_path: Path, con) -> Path:
    dst = db_path.with_name(f"{db_path.name}.bak-convert-{datetime.now():%Y%m%d-%H%M%S}")
    with sqlite3.connect(str(dst)) as out:
        con.backup(out)
    out.close()
    return dst


def run(cfg, con, db_path: Path, *, apply: bool, limit: int, keep_next: int,
        shorts_dir: Path) -> dict:
    add_cut_on_post_columns(con)
    rows = con.execute(
        "SELECT * FROM catalog_shorts WHERE status='pending' AND coalesce(cut_on_post,0)=0 "
        "AND mp4_path IS NOT NULL ORDER BY created_at ASC, id ASC").fetchall()
    kept, rows = rows[:keep_next], rows[keep_next:]    # the dispatcher serves these next
    reasons = collections.defaultdict(list)
    todo = []
    cache: dict = {}
    for r in rows:
        values, why = prove(cfg, con, r, shorts_dir, cache)
        if why:
            reasons[why].append(r["id"])
        elif not limit or len(todo) < limit:
            todo.append((r, values))
    stale = orphans(con, shorts_dir)

    def size(p):
        return Path(p).stat().st_size if p and Path(p).exists() else 0
    would_free = sum(size(r["mp4_path"]) + size(r["thumb_path"]) for r, _ in todo)
    would_free += sum(size(p) for _, p in stale)
    print(f"pending pre-cut: {len(kept) + len(rows)}  kept as buffer: {len(kept)}  "
          f"provable: {len(todo)}{' (limited)' if limit else ''}  orphan files: {len(stale)}")
    for why, ids in sorted(reasons.items(), key=lambda x: -len(x[1])):
        print(f"  not provable - {why}: {len(ids)}  e.g. ids {ids[:5]}")
    print(f"{'freeing' if apply else 'would free'}: {would_free / 1024 ** 3:.2f} GB")
    result = {"kept": len(kept), "todo": [r["id"] for r, _ in todo],
              "reasons": {k: v for k, v in reasons.items()}, "orphans": stale,
              "converted": 0, "freed": 0}
    if not apply or not (todo or stale):
        return result

    print(f"backup: {backup(db_path, con)}")
    for row_id, path in stale:
        result["freed"] += unlink_files(con, row_id, [path], shorts_dir)
    for r, v in todo:
        cur = con.execute(
            "UPDATE catalog_shorts SET cut_on_post=1, clip_start=?, clip_end=?, clip_srt=?, "
            "intro_offset=?, cut_settings_json=?, cut_attempts=0, mp4_path=NULL, thumb_path=NULL "
            "WHERE id=? AND status='pending' AND coalesce(cut_on_post,0)=0 AND mp4_path=?",
            (v["clip_start"], v["clip_end"], v["clip_srt"], v["intro_offset"],
             v["cut_settings_json"], r["id"], r["mp4_path"]))
        con.commit()
        if cur.rowcount != 1:
            print(f"  id={r['id']} changed meanwhile, left as is")
            continue
        result["converted"] += 1
        result["freed"] += unlink_files(con, r["id"], [r["mp4_path"], r["thumb_path"]], shorts_dir)
    print(f"converted: {result['converted']}  freed: {result['freed'] / 1024 ** 3:.2f} GB")
    return result


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true", help="change the database and delete files")
    ap.add_argument("--limit", type=int, default=0, help="convert at most N rows")
    ap.add_argument("--keep-next", type=int, default=60,
                    help="leave the next N pending pre-cut shorts (posting order) as they are")
    args = ap.parse_args()
    if args.keep_next < 15:
        sys.exit("--keep-next below 15 could pull a file from under a running dispatcher "
                 "(it holds the next 15 pre-cut rows while it works)")
    cfg = Config(str(W.ROOT / "config.json"))
    con = sqlite3.connect(str(W.DB))
    con.row_factory = sqlite3.Row
    run(cfg, con, W.DB, apply=args.apply, limit=args.limit, keep_next=args.keep_next,
        shorts_dir=W.CATALOG_SHORTS_DIR)
    con.close()


if __name__ == "__main__":
    main()
