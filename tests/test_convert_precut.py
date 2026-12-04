"""convert_precut_shorts: pending pre-cut shorts become cut-on-post rows only when provable.

Real ffmpeg files, a temp sqlite and temp metadata/SRT caches; nothing touches the network.
"""
import json
from pathlib import Path

import pytest

from conftest import SRT, FakeCfg, make_video

import catalog_full_worker as W
import convert_precut_shorts as C
import shorts_dispatcher as D

CLIPS = [{"start_seconds": 1.0, "end_seconds": 5.0, "reason": "r", "suggested_short_title": "عنوان ١"},
         {"start_seconds": 4.0, "end_seconds": 7.0, "reason": "r", "suggested_short_title": "عنوان ٢"}]


@pytest.fixture
def env(tmp_path, monkeypatch, db):
    meta = tmp_path / "meta"
    meta.mkdir()
    monkeypatch.setattr(W, "SRT_CACHE", meta)
    monkeypatch.setattr(W, "CATALOG_MYSQL", ["false"])        # no SRT fetch beyond the cache
    shorts = tmp_path / "catalog_shorts"
    cfg = FakeCfg(tmp_path)
    db_path = Path(db.execute("PRAGMA database_list").fetchone()[2])

    def parent(pid, src, quality="720", srt=SRT, clips=CLIPS):
        db.execute("INSERT INTO catalog_videos (id, youtube_id, download_quality, reupload_yt_id) "
                   "VALUES (?,?,?,?)", (pid, src, quality, f"RE{pid}"))
        if clips is not None:
            (meta / f"{src}.meta.json").write_text(json.dumps(
                {"title": "t", "description": "d", "important_clips": clips}), encoding="utf-8")
        if srt:
            (meta / f"{src}.srt").write_text(srt, encoding="utf-8")

    def short(pid, src, idx, seconds, created, title=None):
        d = shorts / f"RE{pid}"
        d.mkdir(parents=True, exist_ok=True)
        mp4 = make_video(d / f"{src}_short_{idx:02d}.mp4", seconds)
        mp4.with_suffix(".jpg").write_bytes(b"jpg")
        cur = db.execute(
            "INSERT INTO catalog_shorts (parent_catalog_id, parent_yt_id, clip_index, mp4_path, "
            "thumb_path, title, status, created_at) VALUES (?,?,?,?,?,?,'pending',?)",
            (pid, f"RE{pid}", idx, str(mp4), str(mp4.with_suffix(".jpg")),
             title or CLIPS[idx - 1]["suggested_short_title"], created))
        db.commit()
        return cur.lastrowid, mp4

    def run(apply=True, limit=0, keep_next=0):
        return C.run(cfg, db, db_path, apply=apply, limit=limit, keep_next=keep_next,
                     shorts_dir=shorts)

    return type("Env", (), dict(parent=staticmethod(parent), short=staticmethod(short),
                                run=staticmethod(run), db=db, tmp=tmp_path, db_path=db_path))


def row(db, i):
    return db.execute("SELECT * FROM catalog_shorts WHERE id=?", (i,)).fetchone()


def test_provable_row_converts_and_files_go(env):
    env.parent(1, "SRC1")
    i, mp4 = env.short(1, "SRC1", 1, 4, "2026-11-01")
    res = env.run()
    r = row(env.db, i)
    assert res["converted"] == 1 and not mp4.exists() and not mp4.with_suffix(".jpg").exists()
    assert (r["cut_on_post"], r["clip_start"], r["clip_end"], r["mp4_path"], r["thumb_path"]) == \
        (1, 1.0, 5.0, None, None)
    assert r["intro_offset"] is None and r["status"] == "pending" and r["cut_attempts"] == 0
    assert r["clip_srt"] == W.srt_window(SRT, 1.0, 5.0)
    assert json.loads(r["cut_settings_json"]) == W.cut_settings(FakeCfg(env.tmp))
    assert list(env.tmp.glob("abuhafs.db.bak-convert-*"))        # backup taken first
    # the dispatcher would pull the source at offset 0, the file the clip was cut from
    p = env.db.execute("SELECT * FROM catalog_videos WHERE id=1").fetchone()
    assert D.pick_copy(None, p, r["intro_offset"], {}) == ("SRC1", 0.0)


@pytest.mark.parametrize("case,reason", [
    ("no_meta", "no prepared metadata"),
    ("index", "clip index not in metadata"),
    ("duration", "duration differs"),
    ("title", "metadata clip title differs"),
    ("no_srt", "no captions for the clip window"),
    ("local", "local parent: intro offset of the re-upload unknown"),
])
def test_unprovable_row_is_left_alone(env, case, reason):
    env.parent(1, "SRC1", quality="local" if case == "local" else "720",
               srt=None if case == "no_srt" else SRT, clips=None if case == "no_meta" else CLIPS)
    if case == "index":
        env.db.execute("UPDATE catalog_videos SET youtube_id='SRC1'")
        i, mp4 = env.short(1, "SRC1", 3, 4, "2026-11-01", title="x")
    else:
        i, mp4 = env.short(1, "SRC1", 1, 7 if case == "duration" else 4, "2026-11-01",
                           title="غيره" if case == "title" else None)
    before = dict(row(env.db, i))
    res = env.run()
    assert res["reasons"] == {reason: [i]} and res["converted"] == 0
    assert dict(row(env.db, i)) == before and mp4.exists()
    assert not list(env.tmp.glob("abuhafs.db.bak-convert-*"))    # nothing to do, no backup


def test_dry_run_changes_nothing(env):
    env.parent(1, "SRC1")
    i, mp4 = env.short(1, "SRC1", 1, 4, "2026-11-01")
    before = dict(row(env.db, i))
    res = env.run(apply=False)
    assert res["todo"] == [i] and dict(row(env.db, i)) == before and mp4.exists()


def test_keep_next_and_limit(env):
    env.parent(1, "SRC1")
    env.parent(2, "SRC2")
    a, _ = env.short(1, "SRC1", 1, 4, "2026-11-01")
    b, _ = env.short(1, "SRC1", 2, 3, "2026-11-02")
    c, _ = env.short(2, "SRC2", 1, 4, "2026-11-03")
    d, _ = env.short(2, "SRC2", 2, 3, "2026-11-04")
    res = env.run(keep_next=1, limit=2)
    assert res["kept"] == 1 and res["todo"] == [b, c]
    assert [row(env.db, x)["cut_on_post"] for x in (a, b, c, d)] == [0, 1, 1, 0]


def test_non_pending_and_outside_files_untouched(env, tmp_path):
    env.parent(1, "SRC1")
    i, mp4 = env.short(1, "SRC1", 1, 4, "2026-11-01")
    env.db.execute("UPDATE catalog_shorts SET status='failed' WHERE id=?", (i,))
    outside = make_video(tmp_path / "SRC1_short_02.mp4", 3)
    j = env.db.execute("INSERT INTO catalog_shorts (parent_catalog_id, parent_yt_id, clip_index, "
                       "mp4_path, title, status, created_at) VALUES (1,'RE1',2,?,?,'pending','x')",
                       (str(outside), CLIPS[1]["suggested_short_title"])).lastrowid
    env.db.commit()
    res = env.run()
    assert res["converted"] == 0 and res["reasons"] == {"mp4 outside the shorts directory": [j]}
    assert mp4.exists() and outside.exists()


def test_crash_after_commit_leaves_orphan_that_rerun_cleans(env, monkeypatch):
    env.parent(1, "SRC1")
    i, mp4 = env.short(1, "SRC1", 1, 4, "2026-11-01")
    monkeypatch.setattr(C, "unlink_files", lambda *a: (_ for _ in ()).throw(KeyboardInterrupt))
    with pytest.raises(KeyboardInterrupt):
        env.run()
    assert row(env.db, i)["cut_on_post"] == 1 and mp4.exists()   # row fine, file orphaned
    monkeypatch.undo()
    res = env.run()
    assert res["converted"] == 0 and len(res["orphans"]) == 2 and not mp4.exists()
    assert env.run()["orphans"] == []                              # idempotent
    assert row(env.db, i)["cut_on_post"] == 1


def test_converted_rows_keep_their_place_in_the_queue(env, monkeypatch, capsys):
    """A newer pre-cut short must not jump an older converted one."""
    env.parent(1, "SRC1")
    old, _ = env.short(1, "SRC1", 1, 4, "2026-11-01")
    env.parent(2, "SRC2", clips=None)                           # not provable, stays pre-cut
    new, _ = env.short(2, "SRC2", 1, 4, "2026-11-02")
    env.run()
    assert row(env.db, old)["cut_on_post"] == 1 and row(env.db, new)["cut_on_post"] == 0
    monkeypatch.setattr(D, "DB", env.db_path)
    monkeypatch.setattr(D, "Config", lambda p: FakeCfg(env.tmp))
    monkeypatch.setattr(D, "review_short", lambda r: {"verdict": "near", "score": 6.0})
    monkeypatch.setattr("sys.argv", ["shorts_dispatcher.py", "--dry-run", "--limit", "2"])
    D.main()
    order = [int(line.split("id=")[1].split()[0]) for line in capsys.readouterr().out.splitlines()
             if "WOULD POST" in line]
    assert order == [old, new]
