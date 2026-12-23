import sqlite3

import queue_films
import shorts_dispatcher


def test_only_whole_files_once_with_their_lecture(tmp_path):
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE catalog_videos (id INTEGER, youtube_id TEXT, reupload_yt_id TEXT, process_status TEXT)")
    con.execute("INSERT INTO catalog_videos VALUES (7,'src','ours','uploaded'), (8,'src2','','pending')")
    con.execute("CREATE TABLE catalog_shorts (mp4_path TEXT, priority INTEGER)")
    rows = []
    for n, yt in enumerate(("src", "src2", "src", "src")):
        f = tmp_path / f"{n}.mp4"
        f.write_bytes(b"x" * 5)
        rows.append({"yt": yt, "series": "s", "clip_index": 0, "mp4": str(f), "jpg": "", "title": "t", "description": "d",
                     "tags": [], "bytes": 5, "hold": n == 0})
    rows[2]["bytes"] = 9
    con.execute("INSERT INTO catalog_shorts VALUES (?,1)", (rows[3]["mp4"],))
    out, counts = queue_films.plan(con, rows)
    assert [(r[0], r[2], r[-1]) for r in out] == [(7, "https://youtu.be/ours", "skipped"), (8, None, "pending")]
    assert (counts["no file"], counts["known"], counts["no lecture"]) == (1, 1, 1)


def _post(monkeypatch, tmp_path, con=None, **row):
    seen = {}
    mp4 = tmp_path / "f.mp4"
    mp4.write_bytes(b"x")
    D, P = shorts_dispatcher, shorts_dispatcher.P
    monkeypatch.setattr(D, "upload_short", lambda **k: seen.update(description=k["description"]) or "SHORT")
    monkeypatch.setattr(D, "set_thumbnail", lambda y, i, path: seen.update(picture=str(path)))
    monkeypatch.setattr(P, "make_short_thumbnail", lambda **k: seen.update(made=True))
    monkeypatch.setattr(P, "link_short_to_main", lambda *a, **k: seen.update(linked=k["main_id"]) or {})
    for name in ("_publish_short_to_fb_reel", "_publish_short_to_telegram", "_publish_to_telegram_native"):
        if hasattr(P, name):
            monkeypatch.setattr(P, name, lambda *a, **k: None)
    base = {"mp4_path": str(mp4), "thumb_path": "", "series": "", "parent_url": "", "parent_yt_id": "", "next_teaser": "",
            "clip_index": 0, "title": "t", "description": "d", "tags_json": "[]", "priority": 1, "id": 1, "parent_catalog_id": None}
    cfg = type("C", (), {"youtube": {}, "channel_branding": {}, "thumbnail": {}, "project_root": tmp_path})()
    D.post_one_short(cfg, None, con, {**base, **row}, ig_allowed=False)
    return seen


def test_film_uses_its_own_picture_and_no_empty_link(monkeypatch, tmp_path):
    jpg = tmp_path / "own.jpg"
    jpg.write_bytes(b"x")
    seen = _post(monkeypatch, tmp_path, thumb_path=str(jpg))
    assert seen["picture"] == str(jpg) and "made" not in seen
    assert "شاهد المحاضرة" not in seen["description"] and "linked" not in seen


def test_clip_still_gets_the_made_picture_and_the_link(monkeypatch, tmp_path):
    seen = _post(monkeypatch, tmp_path, priority=0, parent_yt_id="M", parent_url="https://youtu.be/M")
    assert seen["made"] and seen["linked"] == "M" and "https://youtu.be/M" in seen["description"]


def test_lecture_published_after_the_film_was_queued(monkeypatch, tmp_path):
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE catalog_videos (id INTEGER, reupload_yt_id TEXT, process_status TEXT)")
    con.execute("INSERT INTO catalog_videos VALUES (7,'LATE','uploaded'), (8,'','pending')")
    assert _post(monkeypatch, tmp_path, con, parent_catalog_id=7)["linked"] == "LATE"
    assert "linked" not in _post(monkeypatch, tmp_path, con, parent_catalog_id=8)
