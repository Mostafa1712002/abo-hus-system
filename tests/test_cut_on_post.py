"""Cut-on-post: the worker queues shorts without a file, the dispatcher cuts them on their day.

Network is never touched: YouTube is a fake object, downloads copy a locally generated
video, posting is replaced. The cut itself is the real ffmpeg cut_clip.
"""
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import SRT, FakeCfg, make_video, probe

import catalog_full_worker as W
import shorts_dispatcher as D
from catalog_download_worker import _reason
from src.ai_generator import ImportantClip, VideoMetadata
from src.shorts_cutter import srt_window


# --------------------------------------------------------------------------- fakes
class FakeYouTube:
    """videos().list -> privacy per id; videos().update -> no-op. Counts list calls."""

    def __init__(self, privacy=None):
        self.privacy = privacy or {}
        self.list_calls = 0

    def videos(self):
        yt = self

        class _V:
            def list(self, part, id):
                yt.list_calls += 1
                p = yt.privacy.get(id)
                items = [{"status": {"privacyStatus": p}}] if p else []
                return SimpleNamespace(execute=lambda: {"items": items})

            def update(self, **kw):
                return SimpleNamespace(execute=lambda: {})
        return _V()


def clips():
    return [ImportantClip(2.0, 6.0, "r", "عنوان ١", "هوك", "وصف ١", ["وسم"]),
            ImportantClip(5.0, 8.0, "r", "عنوان ٢", "", "وصف ٢", [])]


@pytest.fixture
def worker_env(tmp_path, monkeypatch):
    """process_video with every upload/post replaced; returns a runner."""
    lecture = make_video(tmp_path / "SRC123.mp4", 10)
    md = VideoMetadata(title="محاضرة", description="وصف", chapters=[], hashtags=[],
                       important_clips=clips())
    monkeypatch.setattr(W, "fetch_srt", lambda yt: SRT)
    monkeypatch.setattr(W, "load_cached_md", lambda yt: md)
    monkeypatch.setattr(W, "upload_video", lambda *a, **k: "MAIN1")
    monkeypatch.setattr(W, "set_thumbnail", lambda *a, **k: None)
    monkeypatch.setattr(W, "make_branded_thumbnail", lambda title, out: Path(out).write_bytes(b"x"))
    monkeypatch.setattr(W.P, "_compute_next_teaser", lambda **k: "التالي")
    monkeypatch.setattr(W.P, "_publish_full_video_to_fb", lambda **k: None)
    monkeypatch.setattr(W.P, "_publish_full_video_to_telegram", lambda **k: None)
    monkeypatch.setattr(W, "CATALOG_SHORTS_DIR", tmp_path / "catalog_shorts")
    intro = tmp_path / "with_intro.mp4"
    monkeypatch.setattr(W, "prepend_intro", lambda src, out: str(make_video(intro, 13)))

    def run(**shorts):
        row = {"id": 7, "youtube_id": "SRC123", "series": "", "series_slug": "s",
               "title": "محاضرة", "mp4_path": str(lecture)}
        return W.process_video(FakeCfg(tmp_path, **shorts), FakeYouTube(), None, row)
    return run


# --------------------------------------------------------------------------- worker
def test_flag_on_enqueues_without_cutting(worker_env, tmp_path, monkeypatch):
    monkeypatch.setattr(W, "cut_all_shorts", lambda **k: pytest.fail("must not cut"))
    res = worker_env(cut_on_post=True)
    enq = res["_shorts_to_enqueue"]
    assert enq["cut_on_post"] and enq["cut_paths"] == []
    assert enq["intro_offset"] == pytest.approx(3.0, abs=0.1)   # 13 s with intro - 10 s
    assert enq["settings"]["burn_subtitles"] is True
    assert not (tmp_path / "catalog_shorts").exists()           # nothing on disk


def test_flag_off_cuts_as_before(worker_env, tmp_path, monkeypatch):
    called = {}

    def fake_cut(**k):
        called.update(k)
        out = Path(k["output_dir"]) / "SRC123_short_01.mp4"
        out.write_bytes(b"x")
        return [out]
    monkeypatch.setattr(W, "cut_all_shorts", fake_cut)
    res = worker_env()                       # flag missing = off
    assert called["output_dir"] == tmp_path / "catalog_shorts" / "MAIN1"
    assert res["_shorts_to_enqueue"].get("cut_on_post") is None
    assert res["_shorts_to_enqueue"]["cut_paths"] == [str(tmp_path / "catalog_shorts/MAIN1/SRC123_short_01.mp4")]


def _run_worker_main(monkeypatch, tmp_path, db, res):
    db.execute("INSERT INTO catalog_videos (id, youtube_id, series_slug, download_status, "
               "process_status, mp4_path) VALUES (7,'SRC123','s','downloaded','pending',?)",
               (str(tmp_path / "gone.mp4"),))
    db.commit()
    monkeypatch.setattr(W, "DB", Path(db.execute("PRAGMA database_list").fetchone()[2]))
    monkeypatch.setattr(W, "Config", lambda p: FakeCfg(tmp_path))
    monkeypatch.setattr(W, "GeminiGenerator", lambda **k: None)
    monkeypatch.setattr(W, "get_youtube_service", lambda *a: FakeYouTube())
    monkeypatch.setattr(W, "process_video", lambda *a, **k: res)
    monkeypatch.setattr("sys.argv", ["catalog_full_worker.py", "--limit", "1"])
    W.main()


def test_worker_main_inserts_fileless_rows(monkeypatch, tmp_path, db):
    res = {"main_id": "MAIN1", "_shorts_to_enqueue": {
        "cut_on_post": True, "clips": clips(), "cut_paths": [], "parent_url": "https://youtu.be/MAIN1",
        "series": "س", "next_teaser": "", "srt_text": SRT, "intro_offset": 3.0,
        "settings": {"output_aspect": "9:16", "burn_subtitles": True}}}
    _run_worker_main(monkeypatch, tmp_path, db, res)
    rows = db.execute("SELECT * FROM catalog_shorts ORDER BY clip_index").fetchall()
    assert [r["clip_index"] for r in rows] == [1, 2]
    r = rows[0]
    assert r["mp4_path"] is None and r["cut_on_post"] == 1 and r["status"] == "pending"
    assert (r["clip_start"], r["clip_end"], r["intro_offset"]) == (2.0, 6.0, 3.0)
    assert "الحمد لله" in r["clip_srt"] and "والصلاة" not in r["clip_srt"]
    assert r["title"] == "عنوان ١" and json.loads(r["tags_json"]) == ["وسم"]
    assert json.loads(r["cut_settings_json"])["burn_subtitles"] is True


def test_worker_main_flag_off_rows_keep_files(monkeypatch, tmp_path, db):
    res = {"main_id": "MAIN1", "_shorts_to_enqueue": {
        "clips": clips()[:1], "cut_paths": ["/x/SRC123_short_01.mp4"],
        "parent_url": "u", "series": "", "next_teaser": ""}}
    _run_worker_main(monkeypatch, tmp_path, db, res)
    r = db.execute("SELECT * FROM catalog_shorts").fetchone()
    assert r["mp4_path"] == "/x/SRC123_short_01.mp4" and r["cut_on_post"] == 0


def test_schema_step_is_idempotent(db):
    D.ensure_shorts_table(db)
    D.ensure_shorts_table(db)
    W.ensure_shorts_table(db)
    cols = [r[1] for r in db.execute("PRAGMA table_info(catalog_shorts)")]
    assert cols.count("cut_on_post") == 1 and "cut_attempts" in cols


def test_srt_window_keeps_overlap_and_shifts():
    out = srt_window(SRT, 2.0, 5.0, shift=3.0)
    assert "00:00:04,000 --> 00:00:06,000" in out     # block 1 shifted by 3 s
    assert "00:00:06,000 --> 00:00:08,500" in out     # block 2
    assert "والصلاة" not in out                        # block 3 is after the clip


# --------------------------------------------------------------------------- dispatcher
def add_parent(db, *, cid=1, src="SRC123", reupload="RE1", quality="720"):
    db.execute("INSERT INTO catalog_videos (id, youtube_id, download_quality, reupload_yt_id, "
               "process_status) VALUES (?,?,?,?,'uploaded')", (cid, src, quality, reupload))


def add_short(db, *, parent=1, mp4=None, offset=3.0, attempts=0, clip=(2.0, 6.0)):
    cur = db.execute(
        "INSERT INTO catalog_shorts (parent_catalog_id, parent_yt_id, parent_url, series, "
        "clip_index, mp4_path, thumb_path, title, description, tags_json, status, created_at, "
        "cut_on_post, clip_start, clip_end, clip_srt, intro_offset, cut_settings_json, cut_attempts) "
        "VALUES (?,?,?,?,1,?,?,'t','d','[]','pending',datetime('now'),?,?,?,?,?,?,?)",
        (parent, "RE1", "https://youtu.be/RE1", "", mp4,
         str(Path(mp4).with_suffix(".jpg")) if mp4 else None, 0 if mp4 else 1,
         None if mp4 else clip[0], None if mp4 else clip[1],
         None if mp4 else srt_window(SRT, *clip), None if mp4 else offset,
         None if mp4 else json.dumps({"output_aspect": "9:16", "burn_subtitles": True,
                                      "subtitle_font_size": 48}), attempts))
    db.commit()
    return cur.lastrowid


HINT = ("Use --cookies-from-browser or --cookies for the authentication. See  https://github.com/yt-dlp/yt-dlp/wiki/"
        "FAQ#how-do-i-pass-cookies-to-yt-dlp  for how to manually pass cookies. Also see  https://github.com/yt-dlp/"
        "yt-dlp/wiki/Extractors#exporting-youtube-cookies  for tips on effectively exporting YouTube cookies")
BOT_WALL = ("WARNING: [youtube] No title found in player responses\n"
            "ERROR: [youtube] BLOCKED1: Sign in to confirm you\u2019re not a bot. This helps protect our community. " + HINT)
PRIVATE_VIDEO = ("ERROR: [youtube] PRIVATE1: Private video. Sign in if you've been granted access to this video. " + HINT)


@pytest.fixture
def dispatch(tmp_path, monkeypatch, db):
    """run_queue with downloads and posting replaced. Returns (runner, record)."""
    rec = {"downloads": [], "posted": [], "seen_files": []}
    source = make_video(tmp_path / "lecture_src.mp4", 10)
    with_intro = make_video(tmp_path / "lecture_re.mp4", 13)

    def fake_download(yt_id, out, fmt="720"):
        rec["downloads"].append(yt_id)
        if yt_id.startswith("BLOCKED"):
            raise RuntimeError("yt-dlp rc=1: " + _reason(BOT_WALL))
        if yt_id.startswith("PRIVATE"):
            raise RuntimeError("yt-dlp rc=1: " + _reason(PRIVATE_VIDEO))
        if yt_id.startswith("BROKEN"):
            Path(out).write_bytes(b"half")          # partial left at the final name
            raise RuntimeError("yt-dlp rc=1: HTTP Error 403")
        shutil.copy(with_intro if yt_id.startswith("RE") else source, out)
        return {"bytes": Path(out).stat().st_size}
    monkeypatch.setattr("catalog_download_worker.loader_download", fake_download)

    def fake_post(cfg, youtube, con, row, *, ig_allowed):
        mp4 = Path(row["mp4_path"])
        if not mp4.exists():
            raise FileNotFoundError(f"short mp4 missing: {mp4}")
        rec["seen_files"].append(probe(mp4))
        rec["posted"].append(row["id"])
        return {"yt": f"YT{row['id']}", "fb": "FB", "ig": None, "tg": 5, "ig_attempted": 1}
    monkeypatch.setattr(D, "post_one_short", fake_post)

    def run(youtube, limit=1, **shorts):
        cfg = FakeCfg(tmp_path, **shorts)
        cands = db.execute("SELECT * FROM catalog_shorts WHERE status='pending' "
                           "ORDER BY created_at, id").fetchall()
        return D.run_queue(cfg, youtube, db, cands, limit=limit, ig_budget=0)[:2]
    return run, rec


def row(db, sid):
    return db.execute("SELECT * FROM catalog_shorts WHERE id=?", (sid,)).fetchone()


def test_materialises_from_public_reupload_with_offset(dispatch, db, tmp_path):
    run, rec = dispatch
    add_parent(db)
    sid = add_short(db)
    assert run(FakeYouTube({"RE1": "unlisted"})) == (1, 0)
    assert rec["downloads"] == ["RE1"]
    clip = rec["seen_files"][0]
    assert (clip["width"], clip["height"]) == ("1080", "1920")
    assert float(clip["duration"]) == pytest.approx(4.0, abs=0.15)
    r = row(db, sid)
    assert r["status"] == "posted" and r["yt_short_id"] == f"YT{sid}" and r["mp4_path"] is None
    assert list((tmp_path / "work").iterdir()) == []          # clip + lecture gone


def test_offset_applied_only_to_reupload(dispatch, db, monkeypatch):
    run, rec = dispatch
    calls = []
    real_cut = D.cut_clip

    def spy(**k):
        calls.append((k["start_seconds"], k["end_seconds"], Path(k["srt_path"]).read_text(encoding="utf-8")))
        return real_cut(**k)
    monkeypatch.setattr(D, "cut_clip", spy)
    add_parent(db, cid=1, reupload="RE1")
    add_parent(db, cid=2, src="SRC2", reupload="REPRIV")
    add_short(db, parent=1)
    add_short(db, parent=2)
    run(FakeYouTube({"RE1": "public", "REPRIV": "private"}), limit=2)
    assert rec["downloads"] == ["RE1", "SRC2"]
    (s1, e1, srt1), (s2, e2, srt2) = calls
    assert (s1, e1) == (5.0, 9.0) and "00:00:04,000 --> 00:00:06,000" in srt1   # +3 s intro
    assert (s2, e2) == (2.0, 6.0) and "00:00:01,000 --> 00:00:03,000" in srt2   # source as-is


def test_privacy_api_error_is_a_skip_not_an_attempt(dispatch, db):
    run, rec = dispatch
    add_parent(db, cid=1, src="L-x", reupload="RE1", quality="local")
    sid = add_short(db)

    class Broken(FakeYouTube):
        def videos(self):
            raise RuntimeError("503 backend error")
    assert run(Broken()) == (0, 0)
    assert row(db, sid)["cut_attempts"] == 0 and row(db, sid)["status"] == "pending"


def test_private_reupload_falls_back_to_source(dispatch, db):
    run, rec = dispatch
    add_parent(db)
    add_short(db)
    assert run(FakeYouTube({"RE1": "private"})) == (1, 0)
    assert rec["downloads"] == ["SRC123"]


def test_private_local_parent_is_skipped_and_next_one_posts(dispatch, db):
    run, rec = dispatch
    add_parent(db, cid=1, src="L-local-x-3", reupload="REPRIV", quality="local")
    add_parent(db, cid=2, src="SRC2", reupload="RE2")
    s1 = add_short(db, parent=1)
    s2 = add_short(db, parent=2)
    assert run(FakeYouTube({"REPRIV": "private", "RE2": "public"})) == (1, 0)
    assert rec["downloads"] == ["RE2"] and rec["posted"] == [s2]
    r1 = row(db, s1)
    assert r1["status"] == "pending" and r1["cut_attempts"] == 0 and r1["last_error"] is None


def test_download_failure_counts_attempts_then_fails_and_cleans_up(dispatch, db, tmp_path):
    run, rec = dispatch
    add_parent(db, cid=1, src="BROKEN1", reupload="", quality="720")
    add_parent(db, cid=2, src="SRC2", reupload="RE2")
    bad = add_short(db, parent=1)
    good = add_short(db, parent=2)
    yt = FakeYouTube({"RE2": "public"})
    assert run(yt) == (1, 0)                     # the bad one never blocks the good one
    r = row(db, bad)
    assert (r["status"], r["cut_attempts"]) == ("pending", 1)
    assert "403" in r["last_error"] and "attempt 1" in r["last_error"]
    assert row(db, good)["status"] == "posted"
    assert list((tmp_path / "work").iterdir()) == []          # no partial download left
    run(yt)
    run(yt)
    r = row(db, bad)
    assert (r["status"], r["cut_attempts"]) == ("failed", 3)


def test_youtube_blocking_the_server_costs_no_attempt_and_stops_cutting_for_the_run(dispatch, db, tmp_path):
    run, rec = dispatch
    add_parent(db, cid=1, src="BLOCKED1", reupload="", quality="720")
    add_parent(db, cid=2, src="SRC2", reupload="RE2")
    first = add_short(db, parent=1)
    second = add_short(db, parent=2)
    assert run(FakeYouTube({"RE2": "public"})) == (0, 0)
    assert rec["downloads"] == ["BLOCKED1"]                    # no second download into the same wall
    for sid in (first, second):
        assert (row(db, sid)["status"], row(db, sid)["cut_attempts"]) == ("pending", 0)
    assert list((tmp_path / "work").iterdir()) == []


def test_a_private_parent_is_a_failed_attempt_not_a_block(dispatch, db):
    run, rec = dispatch
    add_parent(db, cid=1, src="PRIVATE1", reupload="", quality="720")
    add_parent(db, cid=2, src="SRC2", reupload="RE2")
    dead = add_short(db, parent=1)
    good = add_short(db, parent=2)
    assert run(FakeYouTube({"RE2": "public"})) == (1, 0)       # cutting goes on past it
    assert (row(db, dead)["status"], row(db, dead)["cut_attempts"]) == ("pending", 1)
    assert "Private video" in row(db, dead)["last_error"]
    assert row(db, good)["status"] == "posted"


def test_cut_failure_cleans_up(dispatch, db, tmp_path, monkeypatch):
    run, rec = dispatch
    add_parent(db)
    sid = add_short(db)
    monkeypatch.setattr(D, "cut_clip", lambda **k: (_ for _ in ()).throw(RuntimeError("ffmpeg boom")))
    assert run(FakeYouTube({"RE1": "public"})) == (0, 0)
    assert row(db, sid)["cut_attempts"] == 1 and "ffmpeg boom" in row(db, sid)["last_error"]
    assert list((tmp_path / "work").iterdir()) == []


def test_post_failure_after_cut_still_cleans_up(dispatch, db, tmp_path, monkeypatch):
    run, rec = dispatch
    add_parent(db)
    sid = add_short(db)
    monkeypatch.setattr(D, "post_one_short", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("yt down")))
    assert run(FakeYouTube({"RE1": "public"})) == (0, 1)
    assert row(db, sid)["status"] == "failed"                 # same as a pre-cut short
    assert list((tmp_path / "work").iterdir()) == []


def test_disk_floor_blocks_download(dispatch, db):
    run, rec = dispatch
    add_parent(db)
    sid = add_short(db)
    assert run(FakeYouTube({"RE1": "public"}), materialize_min_free_gb=10 ** 9) == (0, 0)
    assert rec["downloads"] == [] and row(db, sid)["cut_attempts"] == 0


def test_old_rows_with_files_post_unchanged(dispatch, db, tmp_path):
    run, rec = dispatch
    mp4 = make_video(tmp_path / "old_short_01.mp4", 2)
    add_parent(db)
    sid = add_short(db, mp4=str(mp4))
    assert run(FakeYouTube()) == (1, 0)
    assert rec["downloads"] == []                              # no download for a cut file
    assert row(db, sid)["status"] == "posted" and not mp4.exists()


def test_dry_run_lists_both_kinds(db, tmp_path, monkeypatch, capsys):
    add_parent(db)
    add_short(db)
    (tmp_path / "x.mp4").write_bytes(b"x")
    add_short(db, mp4=str(tmp_path / "x.mp4"))
    monkeypatch.setattr(D, "DB", Path(db.execute("PRAGMA database_list").fetchone()[2]))
    monkeypatch.setattr(D, "Config", lambda p: FakeCfg(tmp_path))
    monkeypatch.setattr("sys.argv", ["shorts_dispatcher.py", "--limit", "2", "--dry-run"])
    D.main()
    out = capsys.readouterr().out
    assert "CUT-ON-POST 2.0-6.0s offset=3.0" in out and "cut-on-post waiting: 1" in out
    assert "pending picked: 2" in out
    monkeypatch.setattr("sys.argv", ["shorts_dispatcher.py", "--short-id", "1", "--dry-run"])
    D.main()
    out = capsys.readouterr().out
    assert "WOULD POST id=1 " in out and "WOULD POST id=2" not in out
