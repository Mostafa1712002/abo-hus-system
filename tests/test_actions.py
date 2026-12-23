"""The dashboard's buttons: what they write, who may press them, and what undo does."""
import json
import sqlite3

import pytest
from conftest import make_video, new_schema
from test_overview import NOW, SNAP, catalog, client  # noqa: F401  (fixtures)

from src import actions, overview

SITE = [{"id": f"site-{n}", "src_id": str(n), "cat_id": "5", "category": "سلسلة جديدة", "slug": "new-series",
         "ord": "0", "duration": "60", "thumb": "", "title": f"الدرس {n}"} for n in (2, 1)]
SITE += [{"id": "video-1", "src_id": "3", "cat_id": "5", "category": "سلسلة جديدة", "slug": "new-series", "ord": "0",
          "duration": "", "thumb": "", "title": "queued since the snapshot"},
         {"id": "ours", "src_id": "4", "cat_id": "6", "category": "aa-general", "slug": "aa-general", "ord": "0",
          "duration": "", "thumb": "", "title": "درس 5"},
         {"id": "our-copy", "src_id": "5", "cat_id": "5", "category": "سلسلة جديدة", "slug": "new-series", "ord": "0",
          "duration": "", "thumb": "", "title": "already our own upload"}]


@pytest.fixture
def web(client, catalog, tmp_path):  # noqa: F811
    """press(path, field=...) as a logged-in admin on our own site."""
    (tmp_path / "dashboard").mkdir()
    (tmp_path / "dashboard" / "snapshot.json").write_text(json.dumps({**SNAP, "site_only": SITE}), "utf-8")
    client.post("/login", data={"email": "t@example.com", "password": "pw"})

    def press(path, origin="http://testserver", **fields):
        return client.post(path, data=fields, headers={"origin": origin} if origin else {})
    press.client, press.db = client, catalog
    return press


def rows(con, table="catalog_videos"):
    return {r["id"]: dict(r) for r in con.execute(f"SELECT * FROM {table}")}


def everything(con):
    return [line for line in con.iterdump() if 'INTO "users"' not in line]      # a login writes last_login


def last_action(con):
    return con.execute("SELECT MAX(id) FROM dashboard_actions").fetchone()[0]


def test_opening_pages_changes_nothing(web):
    before = everything(web.db)
    for page in ("/", "/queue", "/films", "/films?state=skipped&q=x&page=9", "/inventory", "/inventory/lane-a",
                 "/actions", "/logs", "/media"):
        assert web.client.get(page).status_code == 200, page
    for path in ("/do/pause?place=catalog", "/do/skip?place=motion&item=2", "/undo?item=1"):
        assert web.client.get(path).status_code == 405
    assert everything(web.db) == before


def test_who_may_press(web):
    before = everything(web.db)
    for origin in ("https://evil.example", "null", "", "http://testserver.evil.example"):
        assert web("/do/pause", origin=origin, place="catalog").status_code == 403, origin
        assert web("/undo", origin=origin, item=1).status_code == 403, origin
    web.db.execute("UPDATE users SET is_admin=0")
    web.db.commit()
    assert web("/do/pause", place="catalog").status_code == 403
    assert "/do/" not in web.client.get("/queue").text
    web.client.get("/logout")
    r = web("/do/pause", place="catalog")
    assert r.status_code == 303 and r.headers["location"] == "/login?next=/"
    web.db.execute("UPDATE users SET is_admin=1")
    web.db.commit()
    assert everything(web.db) == before


@pytest.mark.parametrize("fields", (
    {"place": "catalog", "item": 2 + 5},          # in a lane
    {"place": "catalog", "item": 9},              # published
    {"place": "downloads", "item": 1},            # already downloaded
    {"place": "lane:lane-a", "item": 1},          # in the general catalog
    {"place": "lane:nothing", "item": 7},
    {"place": "series:lane-a", "item": 1},
    {"place": "series:nothing"},
    {"place": "motion", "item": 1},               # an automatic cut, not a film
    {"place": "motion", "item": 7},
    {"place": "clips", "item": 1},
    {"place": "catalog", "item": "1 OR 1=1"},
    {"place": "catalog"},
    {},
))
def test_items_must_be_in_the_place_named(web, fields):
    before = everything(web.db)
    for action in ("front", "skip", "retry"):
        assert web(f"/do/{action}", **fields).status_code == 404, action
    assert everything(web.db) == before


def test_other_bad_requests(web):
    before = everything(web.db)
    assert web("/do/delete", place="catalog", item=1).status_code == 404
    assert web("/do/pause", place="clips").status_code == 404         # stopped in crontab, not here
    assert web("/do/pause", place="paused:catalog").status_code == 404
    assert web("/do/per-day", value="4").status_code == 400
    assert web("/undo", item=99).status_code == 404
    assert web("/do/front", place="lane:lane-a", item=11).status_code == 404   # not the lane's current series
    assert web("/do/skip", place="catalog", item=1, back="//evil.example").headers["location"] == "/"
    web("/undo", item=1)
    assert rows(web.db)[1]["process_status"] == "pending"
    assert before[0] == everything(web.db)[0]


@pytest.mark.parametrize("action, fields, changed", (
    ("front", {"place": "catalog", "item": 2}, {2: {"priority": 1}}),
    ("front", {"place": "downloads", "item": 5}, {5: {"priority": 1}}),
    ("front", {"place": "lane:lane-a", "item": 7}, {7: {"priority": 1}}),
    ("front", {"place": "series:zz-general"}, {1: {"priority": 1}, 2: {"priority": 1}}),
    ("front", {"place": "series:aa-general"}, {i: {"priority": 1} for i in (3, 5, 6)}),
    ("skip", {"place": "catalog", "item": 3}, {3: {"process_status": "skipped", "download_status": "skipped"}}),
    ("skip", {"place": "downloads", "item": 6}, {6: {"process_status": "skipped", "download_status": "skipped"}}),
    ("skip", {"place": "series:aa-general", "item": 4}, {4: {"process_status": "skipped", "download_status": "skipped"}}),
    ("skip", {"place": "series:lane-a"}, {i: {"process_status": "skipped", "download_status": "skipped"} for i in (7, 8)}),
    ("retry", {"place": "series:aa-general", "item": 4}, {4: {"process_status": "pending"}}),
))
def test_lesson_buttons_and_undo(web, action, fields, changed):
    new_schema(web.db)
    before = rows(web.db)
    assert web(f"/do/{action}", **fields, back="/queue").headers["location"] == "/queue"
    assert rows(web.db) == {i: {**r, **changed.get(i, {})} for i, r in before.items()}
    assert "/undo" in web.client.get("/queue").text                # offered on the page that opens next
    assert "/undo" not in web.client.get("/queue").text
    assert "t@example.com" in web.client.get("/actions").text
    assert web("/undo", item=1).status_code == 303
    assert rows(web.db) == before
    assert web("/undo", item=1).status_code == 409


def test_film_buttons_and_undo(web):
    before = rows(web.db, "catalog_shorts")
    for action, item, change in (("front", 2, {"priority": 2}), ("skip", 3, {"status": "skipped"})):
        web(f"/do/{action}", place="motion", item=item)
        assert rows(web.db, "catalog_shorts") == {**before, item: {**before[item], **change}}
        web("/undo", item=last_action(web.db))
        assert rows(web.db, "catalog_shorts") == before
    web.db.execute("UPDATE catalog_shorts SET status='failed' WHERE id=3")
    web.db.commit()
    assert web("/do/front", place="motion", item=3).status_code == 404
    web("/do/retry", place="motion", item=3)
    assert rows(web.db, "catalog_shorts")[3]["status"] == "pending"


def test_undo_is_refused_when_the_row_changed(web):
    changes = (
        ("skip", {"place": "catalog", "item": 1}, "UPDATE catalog_videos SET process_status='uploaded' WHERE id=1"),
        ("front", {"place": "catalog", "item": 2}, "UPDATE catalog_videos SET process_status='uploaded' WHERE id=2"),
        ("front", {"place": "motion", "item": 2}, "UPDATE catalog_shorts SET priority=9 WHERE id=2"),
        ("retry", {"place": "series:aa-general", "item": 4}, "UPDATE catalog_videos SET process_status='uploaded' WHERE id=4"),
        ("pause", {"place": "catalog"}, "UPDATE queue_controls SET value='0'"),
        ("add", {"item": "site-1"}, "UPDATE catalog_videos SET download_status='downloading' WHERE youtube_id='site-1'"),
    )
    for action, fields, change in changes:
        assert web(f"/do/{action}", **fields).status_code == 303
        web.db.execute(change)
        web.db.commit()
        before = everything(web.db)
        assert web("/undo", item=last_action(web.db)).status_code == 409, action
        assert everything(web.db) == before, action
    assert "/undo" not in web.client.get("/actions").text


def test_series_can_leave_the_front_after_a_lesson_went_out(web):
    new_schema(web.db)
    web("/do/front", place="series:zz-general")
    web.db.execute("UPDATE catalog_videos SET process_status='uploaded', download_status='archived' WHERE id=1")
    web.db.commit()
    assert web("/undo", item=1).status_code == 303
    assert {i: r["priority"] for i, r in rows(web.db).items() if r["priority"]} == {1: 1}


def test_buttons_reach_the_workers(web, run):
    def next_up(kind):
        with overview.connect() as con:
            queues = overview.parse_queues(SNAP["slots"], overview.user_controls(con))
            return [s["item"]["id"] for s in overview.coming_slots(queues, *overview.rows(con), NOW)
                    if s["kind"] == kind and s["item"]][:1]
    web("/do/front", place="catalog", item=2)
    web("/do/front", place="motion", item=2)
    assert next_up("catalog") == [2] and next_up("motion") == [2]
    assert run("shorts", "--min-priority", "1")[0] == 2
    web("/do/pause", place="motion")
    web("/do/pause", place="catalog")
    assert next_up("catalog") == next_up("motion") == []
    assert run("shorts", "--min-priority", "1") == run("full", "--limit", "1") == []
    assert "متوقفة: الكتالوج العام، الأفلام" in web.client.get("/").text
    web("/undo", item=last_action(web.db))
    assert web.db.execute("SELECT COUNT(*) FROM queue_controls WHERE key='paused:catalog'").fetchone()[0] == 0
    web("/do/resume", place="motion")
    assert run("full", "--limit", "1") == [2]
    assert run("shorts", "--min-priority", "1", "--slot", "2") == []
    web("/do/per-day", value="2")
    assert run("shorts", "--min-priority", "1", "--slot", "2")[0] == 2
    web("/do/skip", place="downloads", item=5)
    assert run("download") == []


def test_button_while_a_worker_writes(web, monkeypatch):
    connect = sqlite3.connect
    monkeypatch.setattr(actions.sqlite3, "connect", lambda *a, **k: connect(*a, **{**k, "timeout": 0}))
    web.db.execute("BEGIN IMMEDIATE")
    assert web("/do/pause", place="catalog").status_code == 503
    web.db.rollback()
    assert web("/do/pause", place="catalog").status_code == 303


def test_pressing_twice_is_one_action(web):
    for _ in range(2):
        assert web("/do/pause", place="catalog").status_code == 303
        assert web("/do/per-day", value="1").status_code == 303
        assert web("/do/front", place="motion", item=3).status_code == 303       # already first
    assert last_action(web.db) == 1


def test_add_site_videos(web):
    web.db.execute("UPDATE catalog_videos SET reupload_yt_id='our-copy' WHERE id=9")
    web.db.commit()
    before = rows(web.db)
    page = web.client.get("/inventory").text
    assert page.count('action="/do/add"') == 3 and "موجود في السلسلة" in page
    assert web("/do/add", value="سلسلة جديدة").status_code == 303
    new = {i: r for i, r in rows(web.db).items() if i not in before}
    assert [r["youtube_id"] for r in new.values()] == ["site-1", "site-2"]
    assert {k: v for k, v in list(new.values())[0].items() if v not in (None, "") and not k.endswith("_at")} == {
        "id": 13, "src_id": 1, "youtube_id": "site-1", "youtube_url": "https://www.youtube.com/watch?v=site-1",
        "title": "الدرس 1", "cat_id": 5, "series": "سلسلة جديدة", "series_slug": "new-series", "ord": 0, "duration": 60,
        "download_status": "pending", "process_status": "pending", "priority": 0}
    for twice in ({"item": "site-1"}, {"value": "سلسلة جديدة"}, {"item": "video-1"}, {"item": "our-copy"}, {"item": "ours"}, {}):
        assert web("/do/add", **twice).status_code == 404, twice
    web("/undo", item=1)
    assert rows(web.db).keys() == before.keys()


def test_film_files(web, tmp_path):
    shorts = tmp_path / "shorts" / "handmade"
    shorts.mkdir(parents=True)
    film = make_video(shorts / "a.mp4", seconds=1, size="64x64")
    secret = make_video(tmp_path / "secret.mp4", seconds=1, size="64x64")
    (shorts / "link.mp4").symlink_to(secret)
    (shorts / "a.txt").write_text("x")
    get = web.client.get

    def path(value, item=2):
        web.db.execute("UPDATE catalog_shorts SET mp4_path=?, thumb_path=? WHERE id=?", (value, value, item))
        web.db.commit()

    path(str(film))
    assert get("/films/2/video").content == film.read_bytes()
    r = get("/films/2/video", headers={"range": "bytes=10-19"})
    assert r.status_code == 206 and r.content == film.read_bytes()[10:20]
    assert r.headers["content-range"] == f"bytes 10-19/{film.stat().st_size}"
    assert get("/films/2/picture").status_code == 404            # not a picture
    for bad in (secret, shorts / "link.mp4", shorts / ".." / ".." / "secret.mp4", shorts / "a.txt", shorts, "/etc/passwd", ""):
        path(str(bad))
        assert get("/films/2/video").status_code == get("/films/2/picture").status_code == 404, bad
    path(str(film), item=1)
    assert get("/films/1/video").status_code == 404              # an automatic cut is not a film
    assert get("/films/99/video").status_code == 404


def test_films_page_with_a_thousand(web):
    web.db.executemany("INSERT INTO catalog_shorts (id, title, series, priority, created_at) VALUES (?,?,?,1,'2026-04-01')",
                       [(i, f"فيلم {i}", "سلسلة") for i in range(100, 1130)])
    web.db.commit()
    page = web.client.get("/films").text
    assert page.count('class="poster"') == 24 and page.count("<video") == 1 and 'preload="none"' in page
    assert "1 من 43" in page and "1,032" in page
    assert web.client.get("/films", params={"q": "فيلم 1129"}).text.count('class="poster"') == 1
    assert web.client.get("/films", params={"page": 99}).text.count('class="poster"') == 1032 - 42 * 24
