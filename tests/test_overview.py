"""Dashboard numbers and queue order, checked against the workers' own code and SQL."""
import importlib
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest
from conftest import make_video, new_schema, put

import dashboard_snapshot as snapshot
from src import overview

NOW = datetime(2026, 12, 23, 8, 30, tzinfo=timezone.utc)
CRONTAB = [
    "0 9,12,15 * * * /bin/bash -c 'venv/bin/python scripts/catalog_full_worker.py --limit 1 >> logs/a.log 2>&1'",
    "0 10,13,16,19 * * * /opt/x/scripts/local_lane.sh lane-a lane-b >> /opt/x/logs/local_lanes.log 2>&1",
    "0 11 * * * /opt/x/scripts/local_lane.sh lane-done >> /opt/x/logs/local_lanes.log 2>&1",
    "0 20 * * * /bin/bash -c 'venv/bin/python scripts/shorts_dispatcher.py --limit 1 --min-priority 1 >> l 2>&1'",
    "# 30 * * * * /bin/bash -c 'venv/bin/python scripts/shorts_dispatcher.py --limit 3 >> l 2>&1'",
    "#PAUSED-PILOT 0 */4 * * * /bin/bash -c 'venv/bin/python scripts/shorts_dispatcher.py --limit 1 >> l 2>&1'",
    "*/30 * * * * /usr/bin/flock -n /tmp/cat_dl.lock /bin/bash /opt/x/scripts/feed_and_advance.sh",
]
SLOTS = snapshot.crontab_slots("\n".join(CRONTAB))
SNAP = {"slots": SLOTS, "generated_at": NOW.isoformat(), "errors": {}, "uploads_per_day": {},
        "failing": {}, "missing_clips": [], "site_only": [], "folders": {}}


@pytest.fixture
def catalog(db, tmp_path, monkeypatch):
    con = db
    rows = [  # slug, ord, download, process
        ("zz-general", 0, "downloaded", "pending"), ("zz-general", 0, "downloaded", "pending"),
        ("aa-general", 5, "downloaded", "pending"), ("aa-general", 6, "downloaded", "failed"),
        ("aa-general", 7, "pending", "pending"), ("aa-general", 1, "failed", "pending"),
        ("lane-a", 4, "source", "pending"), ("lane-a", 2, "local", "pending"), ("lane-a", 1, "archived", "uploaded"),
        ("lane-a", 9, "skipped", "skipped"), ("lane-b", 0, "local", "pending"),
        ("lane-done", 1, "archived", "uploaded"),
    ]
    for i, (slug, order, download, process) in enumerate(rows, 1):
        path = tmp_path / f"{i}.mp4"
        path.write_bytes(b"x")
        con.execute("INSERT INTO catalog_videos (id, youtube_id, youtube_url, title, series, series_slug, ord, "
                    "download_status, process_status, mp4_path) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (i, f"video-{i}", f"https://www.youtube.com/watch?v={i}", f"درس {i} <script>", slug, slug, order,
                     download, process, f"file://{path}" if download == "local" else str(path)))
    con.executemany("INSERT INTO catalog_shorts (id, title, priority, created_at) VALUES (?,?,?,?)",
                    [(1, "a", 0, "2026-01-01"), (2, "b", 1, "2026-03-01"), (3, "c", 1, "2026-02-01")])
    con.commit()
    monkeypatch.setattr(overview, "DATA_DIR", tmp_path)
    return con


def test_buckets_put_every_row_in_one_place(catalog):
    videos, _ = overview.read_rows()
    counts = overview.count_buckets(videos)
    assert counts == {"published": 2, "ready": 4, "archive": 2, "source": 3, "skipped": 1}
    assert sum(counts.values()) == len(videos) == catalog.execute("SELECT COUNT(*) FROM catalog_videos").fetchone()[0]
    assert sum(s["total"] for s in overview.per_series(videos)) == len(videos)


FILM_LINES = [f"0 {hour} * * * venv/bin/python scripts/shorts_dispatcher.py --limit 1 --min-priority 1 --slot {n}"
              for n, hour in enumerate((20, 14, 17), 1)]
DAYS = {
    "nothing set": ({}, {}),
    "order": ({}, {2: 2, 5: 1, 7: 3, 11: 9}),            # 7: a source lesson over the lane's local one
    "catalog paused": ({"paused:catalog": "1"}, {2: 1}),
    "lane paused": ({"paused:lane:lane-a": "1"}, {}),
    "two films": ({"motion_per_day": "2"}, {}),
    "three films, paused": ({"motion_per_day": "3", "paused:motion": "1"}, {}),
}


@pytest.mark.parametrize("day", DAYS)
def test_coming_slots_equal_what_the_workers_take(catalog, run, day):
    """Replay the day: every line of the crontab runs the worker's real main()."""
    user, priorities = DAYS[day]
    if day != "nothing set":
        new_schema(catalog)
        for key, value in user.items():
            put(catalog, key, value)
        catalog.executemany("UPDATE catalog_videos SET priority=? WHERE id=?", [(p, i) for i, p in priorities.items()])
        catalog.commit()
    every_slot = snapshot.crontab_slots("\n".join([line for line in CRONTAB if "--min-priority" not in line] + FILM_LINES))
    with overview.connect() as con:
        queues = overview.parse_queues(every_slot, overview.user_controls(con))
        shown = {(s["at"].hour, s["kind"], s["queue"]): s["item"] for s in overview.coming_slots(queues, *overview.rows(con), NOW)}
    assert shown
    names = {q["key"]: q["name"] for q in queues}

    for minute in range(24 * 60):
        at = NOW + timedelta(minutes=minute + 1)
        for s in every_slot:
            if s["paused"] or s["script"] == "feed_and_advance.sh" or not overview.cron_match(s["times"], at):
                continue
            if s["script"] == "shorts_dispatcher.py":
                took, key = run("shorts", "--limit", "1", "--min-priority", "1", "--slot", str(s["slot"]))[:1], "motion"
                catalog.executemany("UPDATE catalog_shorts SET status='posted' WHERE id=?", [(i,) for i in took])
                catalog.commit()
            elif s["slugs"]:
                slug, key = run("feed", *s["slugs"]), f"lane:{s['slugs'][0]}"
                took = run("full", "--series", slug, "--limit", "1") if slug else []
            else:
                took, key = run("full", "--limit", "1"), "catalog"
            item = shown.pop((at.hour, key.split(":")[0], names[key]), None)
            assert [item["id"]] == took if item else took == [], (day, at, key)
    assert not shown


def test_downloads_order_equals_the_worker(catalog, run):
    new_schema(catalog)
    for first in (6, 5):
        catalog.execute("UPDATE catalog_videos SET priority=priority+? WHERE id=?", (first, first))
        catalog.commit()
        queues = overview.parse_queues(SLOTS)
        shown = overview.queue_rows(next(q for q in queues if q["kind"] == "downloads"), *overview.read_rows())
        catalog.execute("UPDATE catalog_videos SET download_status='pending' WHERE id IN (5,6)")   # as the feeder does
        catalog.commit()
        assert [v["youtube_id"] for v in shown] == run("download")
        catalog.execute("UPDATE catalog_videos SET download_status='failed', priority=0 WHERE id=6")
        catalog.execute("UPDATE catalog_videos SET download_status='pending', priority=0 WHERE id=5")


def test_broken_file_holds_its_lane(catalog):
    catalog.execute("UPDATE catalog_videos SET download_status='broken' WHERE id=8")
    catalog.commit()
    slots = overview.coming_slots(overview.parse_queues(SLOTS), *overview.read_rows(), NOW)
    assert [s["item"] for s in slots if s["queue"] == "الأرشيف 1"] == [None] * 4


def test_alerts(catalog):
    videos, clips = overview.read_rows()
    queues = overview.parse_queues(SLOTS)

    def lines(**changes):
        return [text for text, _ in overview.alerts(videos, clips, queues, {**SNAP, **changes}, NOW)]

    assert lines() == ["فيديو فشل نشره: درس 4 <script>", "قوائم فارغة: الأرشيف 2"]
    old = (NOW - timedelta(hours=3, minutes=1)).isoformat()
    assert lines(generated_at=old)[0] == "آخر تحديث للبيانات: اليوم 7:29 ص"
    assert lines(disk={"free": 19 * overview.GB})[0] == "المساحة الفارغة على السيرفر: 19.0 ج.ب"
    failing = {"video-6": {"count": 3}, "video-5": {"count": 2}, "video-9": {"count": 50}}
    assert lines(failing=failing)[1] == "فيديو واقف في التحميل: درس 6 <script>"
    assert "فيلم فشل نشره: x" in [t for t, _ in overview.alerts(videos, clips, queues, SNAP, NOW,
                                                                 [{"state": "failed", "title": "x"}])]
    assert "فيلم بلا ملف: b" in lines(missing_clips=[1, 2])


def test_paused_queue_and_cron_times():
    queues = {q["kind"]: q for q in overview.parse_queues(SLOTS)}
    assert queues["clips"]["paused"] and not queues["motion"]["paused"]
    assert overview.slots_per_day(queues["downloads"], NOW) == 48
    sunday = datetime(2026, 12, 27, 8, 0, tzinfo=timezone.utc)
    assert overview.cron_match("0 8 * * 7".split(), sunday) and overview.cron_match("0 8 1 * 0".split(), sunday)
    assert not overview.cron_match("0 8 * * 1-5".split(), sunday)


def test_snapshot_logs(tmp_path):
    (tmp_path / "catalog_full.log").write_bytes(
        b"\xff\xc2\x85 broken\n2026-12-22 22:30:00,1 INFO w: \xe2\x9c\x93 DONE aaa -> bbb (x)\n" * 2)
    (tmp_path / "local_lanes.log").write_text(
        "feed s ord=1: loader.to one\nloader.to failed: x\nfeed s ord=1: loader.to one\nloader.to failed: x\n"
        "feed s ord=2: loader.to two\nloader.to failed: x\nfeed s ord=2: loader.to two\n2026 lane -> s\n", "utf-8")
    (tmp_path / "catalog_download.log").write_text("  ✗ ccc  ERROR: a\n" * 2 + "  ✗ ddd  ERROR: a\n" * 3
                                                   + "  ✓ ddd   1.0MB  1s  t\n", "utf-8")
    assert snapshot.uploads_per_day(tmp_path) == {"2026-12-23": 1}      # 22:30 UTC is the next day in Cairo
    assert {k: v["count"] for k, v in snapshot.failing_downloads(tmp_path).items()} == {"ccc": 2, "one": 2}


def test_snapshot_holds_no_command_or_secret(tmp_path, monkeypatch):
    lane = "scripts/local_lane.sh lane-a lane-b --key inlinekey3 >> l"
    (tmp_path / "cron").write_text(
        'TOKEN="hush one"\n'
        f'0 1 * * * TOKEN="hush one" API_KEY=inlinekey2 {lane}\n'
        '0 2 * * * curl -H "Authorization: hush one" https://u:inlinekey2@x/ && python catalog_full_worker.py --limit 2\n')
    (tmp_path / "catalog_download.log").write_text("  ✗ ccc  ERROR: --password hush one inlinekey2\n" * 3, "utf-8")
    (tmp_path / "local_lanes.log").write_text("")
    out = tmp_path / "snapshot.json"
    out.write_text('{"crontab": ["TOKEN=inlinekey2"]}')

    def fail(cmd, *a, **k):
        raise subprocess.CalledProcessError(1, [*cmd, "inlinekey2"], stderr=b"hush one")
    monkeypatch.setattr(snapshot, "run", fail)
    monkeypatch.setattr(sys, "argv", ["x", "--out", str(out), "--logs", str(tmp_path), "--db", str(tmp_path / "no.db"),
                                      "--crontab", str(tmp_path / "cron"), "--root", str(tmp_path)])
    snapshot.main()
    text = out.read_text("utf-8")
    assert not any(word in text for word in ("hush", "inlinekey", "TOKEN", "curl", ">>"))
    saved = json.loads(text)
    assert saved["slots"][0] == {"paused": False, "times": ["0", "1", "*", "*", "*"], "script": "local_lane.sh",
                                 "slugs": ["lane-a", "lane-b"], "limit": 1, "min_priority": 0, "slot": 0}
    assert saved["slots"][1]["limit"] == 2 and saved["failing"] == {"ccc": {"count": 3, "reason": ""}}
    assert saved["errors"]["site_only"] == "CalledProcessError"
    assert out.stat().st_mode & 0o777 == 0o640


def test_failed_source_keeps_its_last_value(tmp_path, monkeypatch):
    out = tmp_path / "snapshot.json"
    out.write_text('{"slots": ["old"], "site_only": [1]}')
    monkeypatch.setattr(sys, "argv", ["x", "--out", str(out), "--logs", str(tmp_path), "--db", str(tmp_path / "no.db"),
                                      "--crontab", str(tmp_path / "no"), "--site", str(tmp_path / "no"),
                                      "--root", str(tmp_path)])
    snapshot.main()
    saved = json.loads(out.read_text())
    assert saved["slots"] == ["old"] and saved["site_only"] == [1]
    assert {"slots", "site_only", "failing"} <= set(saved["errors"]) and saved["disk"]["free"] > 0


def test_automatic_cuts_leave_paused_films():
    line = "0 11 * * * venv/bin/python scripts/shorts_dispatcher.py --limit 1"
    clips = [{"id": 2, "priority": 1}, {"id": 1, "priority": 0}]
    for user, first in (({}, 2), ({"paused:motion": "1"}, 1)):
        queues = overview.parse_queues(snapshot.crontab_slots(line), user)
        assert overview.coming_slots(queues, [], clips, NOW)[0]["item"]["id"] == first


def test_views(catalog, tmp_path, monkeypatch):
    catalog.execute("UPDATE catalog_videos SET reupload_yt_id='lesson-'||id WHERE process_status='uploaded'")
    catalog.execute("UPDATE catalog_videos SET updated_at='2020-01-01' WHERE id=12")
    catalog.execute("UPDATE catalog_shorts SET status='posted', yt_short_id='film' WHERE id=2")
    catalog.execute("UPDATE catalog_shorts SET status='posted', yt_short_id='cut' WHERE id=1")
    catalog.executemany("INSERT INTO catalog_videos (youtube_id, process_status, reupload_yt_id) VALUES (?,'uploaded',?)",
                        [(f"x{i}", f"x{i}") for i in range(60)])
    catalog.commit()
    config = tmp_path / "config.json"
    config.write_text('{"youtube_data_api_key": "hush"}')
    asked = []

    def youtube(ids, key):
        assert key == "hush" and len(ids) <= 50
        asked.extend(ids)
        return {"items": [{"id": i, "statistics": {"viewCount": "7"} if i != "x1" else {}} for i in ids if i != "x0"]}
    monkeypatch.setattr(snapshot, "ask_youtube", youtube)
    views = snapshot.views(tmp_path / "abuhafs.db", config)
    assert set(asked) == {"film", "lesson-9", *(f"x{i}" for i in range(60))}
    assert views["film"] == 7 and views["x1"] == 0 and "x0" not in views


def test_views_error_never_holds_the_key(catalog, tmp_path, monkeypatch, capsys):
    (tmp_path / "config.json").write_text('{"youtube_data_api_key": "hush"}')

    def youtube(ids, key):
        raise OSError(f"https://x/?key={key}")
    monkeypatch.setattr(snapshot, "ask_youtube", youtube)
    out = tmp_path / "snapshot.json"
    monkeypatch.setattr(sys, "argv", ["x", "--out", str(out), "--logs", str(tmp_path), "--db", str(tmp_path / "abuhafs.db"),
                                      "--crontab", str(tmp_path / "no"), "--site", str(tmp_path / "no"),
                                      "--root", str(tmp_path), "--config", str(tmp_path / "config.json")])
    catalog.execute("UPDATE catalog_shorts SET status='posted', yt_short_id='film' WHERE id=2")
    catalog.commit()
    snapshot.main()
    assert json.loads(out.read_text())["errors"]["views"] == "OSError"
    assert "hush" not in out.read_text() + capsys.readouterr().out


def test_film_length_is_kept_after_the_file_is_deleted(catalog, tmp_path):
    film = make_video(tmp_path / "film.mp4", seconds=3, size="64x64")
    catalog.execute("UPDATE catalog_shorts SET mp4_path=? WHERE id=2", (str(film),))
    catalog.commit()
    first = snapshot.film_seconds(tmp_path / "abuhafs.db", tmp_path, {})
    assert first == {"2": 3}                                   # 3 has no file, 1 is not a film
    film.unlink()
    assert snapshot.film_seconds(tmp_path / "abuhafs.db", tmp_path, first) == first


def test_site_videos(catalog):
    text = "\n".join("\t".join(r) for r in (
        ("new-2", "8", "5", "سلسلة جديدة", "new-series", "0", "60", "t.jpg", "الدرس ( 10 )"),
        ("new-1", "7", "5", "سلسلة جديدة", "new-series", "0", "60", "t.jpg", "الدرس ( 9 )"),
        ("ours", "9", "6", "فضائل الصحابة", "c", "0", "", "", "فضائل الصحابة [ 4 ]"),
        ("fresh", "10", "6", "فضائل الصحابة", "c", "0", "", "", "فضائل الصحابة [ 5 ]"),
        ("alone", "11", "", "", "", "0", "", "", "بلا قسم"),
        ("lane", "12", "7", "lane-a", "x", "0", "", "", "درس"),
        ("video-5", "13", "5", "سلسلة جديدة", "new-series", "0", "", "", "queued since the snapshot")))
    catalog.execute("INSERT INTO catalog_videos (youtube_id, title, series, series_slug, ord) "
                    "VALUES ('L-local-4', 'درس 4', 'شرح كتاب فضائل الصحابة من صحيح البخاري', 'local-f', 4)")
    catalog.commit()
    videos, _ = overview.read_rows()
    rows = overview.site_rows(snapshot.site_videos(text), videos, overview.parse_queues(SLOTS))
    assert [v["id"] for v in rows if v["add"]] == ["new-1", "new-2", "fresh"]      # lesson 9 before 10
    assert [v["id"] for v in rows if v["same"]] == ["ours"]
    assert "video-5" not in {v["id"] for v in rows}
    old = [{"id": "new-1", "category": "سلسلة جديدة", "title": "x"}]               # a snapshot from before this change
    assert not overview.site_rows(old, videos, [])[0]["add"]


@pytest.fixture
def client(catalog, tmp_path, monkeypatch):
    import bcrypt
    from fastapi.testclient import TestClient

    from src import db
    engine = db.init_db(tmp_path / "abuhafs.db")
    monkeypatch.setattr(db, "init_db", lambda *a: engine)
    monkeypatch.setenv("ABUHAFS_SHORTS_DIR", str(tmp_path / "shorts"))
    monkeypatch.setenv("ABUHAFS_MEDIA_ROOT", str(tmp_path / "media"))
    monkeypatch.setenv("ABUHAFS_NEW_FILMS_DIR", str(tmp_path / "films_ready"))      # not there until a film is
    sys.modules.pop("src.dashboard_app", None)
    app = importlib.import_module("src.dashboard_app").app
    with db.get_session_factory(engine)() as s:
        s.add(db.User(email="t@example.com", password_hash=bcrypt.hashpw(b"pw", bcrypt.gensalt(4)).decode()))
        s.commit()
    yield TestClient(app, follow_redirects=False, headers={"accept": "text/html"})
    sys.modules.pop("src.dashboard_app", None)


PAGES = ("/", "/queue", "/films", "/films?state=published", "/new-films", "/inventory", "/inventory/lane-a", "/actions", "/logs", "/media")


def test_pages_need_login_and_escape_titles(client, tmp_path):
    for page in (*PAGES, "/catalog", "/films/2/video", "/films/2/picture",
                 "/new-films/-a_0/video", "/new-films/-a_0/picture"):
        r = client.get(page)
        assert r.status_code == 303 and r.headers["location"].startswith("/login"), page
    r = client.post("/login", data={"email": "t@example.com", "password": "pw", "next": "//evil.example"})
    assert r.headers["location"] == "/"
    for snap in (None, SNAP):                 # before the first snapshot the pages still open
        if snap:
            (tmp_path / "dashboard").mkdir()
            (tmp_path / "dashboard" / "snapshot.json").write_text(json.dumps(snap), "utf-8")
        for page in PAGES:
            r = client.get(page)
            assert r.status_code == 200, page
            assert "<script>" not in r.text, page
    assert "الأرشيف 1" in client.get("/queue").text
    assert "درس 8 &lt;script&gt;" in client.get("/inventory/lane-a").text
    for old in ("/catalog", "/series", "/series/a b", "/video/x"):
        assert client.get(old).headers["location"] == "/inventory"
    assert client.get("/inventory/nothing").status_code == 404


def test_new_films(client, tmp_path):
    folder = tmp_path / "films_ready"
    folder.mkdir()
    secret = tmp_path / "secret.mp4"
    secret.write_bytes(b"secret")

    def film(name, raw=None, video=b"0123456789", **info):
        info = {"id": name, "title": "فيلم", "kind": "series", "source": "", "seconds": 24.6,
                "finished_at": "2026-12-24T10:00:00Z", **info}
        if video:
            (folder / f"{name}.mp4").write_bytes(video)
        (folder / f"{name}.json").write_text(raw or json.dumps(info), "utf-8")

    film("-a_0", title="الأول <script>", finished_at="2026-12-24T09:53:14+00:00")
    film("h1", kind="hadith", source="رواه البخاري", finished_at="2026-12-24T22:30:00")
    (folder / "h1.jpg").write_bytes(b"jpg")
    # none of these is shown, and none of them breaks the page
    film("cut", raw='{"id": "cut", "ti')
    film("list", raw="[]")
    film("deep", raw="[" * 60000)
    film("half", title="\ud800")
    film("nan", seconds=float("nan"))
    film("long", seconds=float("inf"))
    film("date", finished_at="0001-01-01T00:00:00+14:00")
    film("kind", kind="other")
    film("other", id="../secret")
    film("no-video", video=None)
    film("bad name")
    film("link", video=None)
    (folder / "link.mp4").symlink_to(secret)

    films = overview.ready_films(folder)
    assert [(f["id"], f["kind"], f["seconds"]) for f in films] == [("h1", "حديث", 25), ("-a_0", "سلسلة", 25)]
    assert films[0]["at"].strftime("%d %H:%M") == "25 00:30"            # Cairo

    client.post("/login", data={"email": "t@example.com", "password": "pw"})
    page = client.get("/new-films").text
    assert 'الأفلام الجديدة <span class="n">2</span>' in page and "رواه البخاري" in page and "0:25" in page
    assert "<script>" not in page and "الأول &lt;script&gt;" in page
    part = client.get("/new-films/-a_0/video", headers={"range": "bytes=2-4"})
    assert (part.status_code, part.content, part.headers["content-range"]) == (206, b"234", "bytes 2-4/10")
    assert client.get("/new-films/h1/picture").content == b"jpg"
    for film_id in ("link", "nothing", "bad%20name", "..%2Fsecret", "%2E%2E%2Fsecret", "h1.mp4%00"):
        assert client.get(f"/new-films/{film_id}/video").status_code == 404, film_id
