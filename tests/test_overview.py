"""Dashboard numbers and queue order, checked against the workers' own code and SQL."""
import ast
import importlib
import json
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest
from conftest import CATALOG_VIDEOS, REPO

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
def catalog(tmp_path, monkeypatch):
    con = sqlite3.connect(tmp_path / "abuhafs.db")
    con.row_factory = sqlite3.Row
    con.execute(CATALOG_VIDEOS)
    con.execute("CREATE TABLE catalog_shorts (id INTEGER PRIMARY KEY, title TEXT, series TEXT, priority INTEGER, "
                "status TEXT DEFAULT 'pending', mp4_path TEXT, cut_on_post INTEGER, created_at TEXT)")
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
    yield con
    con.close()


def worker_sql(script, start):
    """The SELECT as the worker's file has it, so a change there fails here."""
    tree = ast.parse((REPO / "scripts" / script).read_text("utf-8"))
    return next(n.value for n in ast.walk(tree)
                if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value.startswith(start))


def test_buckets_put_every_row_in_one_place(catalog):
    videos, _ = overview.read_rows()
    counts = overview.count_buckets(videos)
    assert counts == {"published": 2, "ready": 4, "archive": 2, "source": 3, "skipped": 1}
    assert sum(counts.values()) == len(videos) == catalog.execute("SELECT COUNT(*) FROM catalog_videos").fetchone()[0]
    assert sum(s["total"] for s in overview.per_series(videos)) == len(videos)


def test_coming_slots_equal_what_the_workers_take(catalog, tmp_path, monkeypatch, capsys):
    """Replay the day: each slot runs the real lane feeder and the worker's own SELECT."""
    queues = overview.parse_queues(SLOTS)
    slots = overview.coming_slots(queues, *overview.read_rows(), NOW)
    assert len(slots) == 9

    feed = importlib.import_module("local_feed")
    monkeypatch.setattr(feed, "DB", tmp_path / "abuhafs.db")
    monkeypatch.setattr(feed, "WORKSPACE", tmp_path / "workspace")
    monkeypatch.setattr(feed, "loader_download", lambda yt, dest: dest.write_bytes(b"x") and {"bytes": 1})
    ready_sql = worker_sql("catalog_full_worker.py", "SELECT * FROM catalog_videos WHERE download_status='downloaded'")
    order_sql = worker_sql("catalog_full_worker.py", " ORDER BY series_slug")
    clips_sql = worker_sql("shorts_dispatcher.py", "SELECT * FROM catalog_shorts WHERE status='pending'")
    lanes = {q["name"]: q["slugs"] for q in queues}

    for slot in slots:
        slug, args = "", ()
        if slot["kind"] == "motion":
            row = catalog.execute(clips_sql, (1,)).fetchone()
        else:
            if slot["kind"] == "lane":
                monkeypatch.setattr(sys, "argv", ["local_feed.py", *lanes[slot["queue"]]])
                capsys.readouterr()
                feed.main()
                slug = capsys.readouterr().out.strip()
                args = (slug,)
            row = catalog.execute(ready_sql + (" AND series_slug=?" if args else "") + order_sql, args).fetchone()
        assert (slot["item"] or {}).get("id") == (row["id"] if row else None), slot
        if row and slot["kind"] != "motion":
            catalog.execute("UPDATE catalog_videos SET process_status='uploaded' WHERE id=?", (row["id"],))
            catalog.commit()


def test_downloads_order_equals_the_feeder(catalog):
    queues = overview.parse_queues(SLOTS)
    shown = overview.queue_rows(next(q for q in queues if q["kind"] == "downloads"), *overview.read_rows())
    catalog.execute("UPDATE catalog_videos SET download_status='pending' WHERE download_status='failed'")
    sql = worker_sql("catalog_download_worker.py", "SELECT * FROM catalog_videos") + " ORDER BY series_slug, ord, id"
    assert [v["id"] for v in shown] == [r["id"] for r in catalog.execute(sql)] == [6, 5]


def test_broken_file_holds_its_lane(catalog):
    catalog.execute("UPDATE catalog_videos SET download_status='broken' WHERE id=8")
    catalog.commit()
    slots = overview.coming_slots(overview.parse_queues(SLOTS), *overview.read_rows(), NOW)
    assert [s["item"] for s in slots if s["queue"] == "الأرشيف 1"] == [None] * 4


def test_alerts(catalog):
    videos, clips = overview.read_rows()
    queues = overview.parse_queues(SLOTS)

    def lines(**changes):
        return overview.alerts(videos, clips, queues, {**SNAP, **changes}, NOW)

    assert lines() == ["فيديو فشل نشره: درس 4 <script>", "قوائم فارغة: الأرشيف 2"]
    old = (NOW - timedelta(hours=3, minutes=1)).isoformat()
    assert lines(generated_at=old)[0] == "آخر تحديث للبيانات: اليوم 7:29 ص"
    assert lines(disk={"free": 19 * overview.GB})[0] == "المساحة الفارغة على السيرفر: 19.0 ج.ب"
    failing = {"video-6": {"count": 3}, "video-5": {"count": 2}, "video-9": {"count": 50}}
    assert lines(failing=failing)[0] == "فيديو واقف في التحميل: درس 6 <script>"
    assert "مقطع بلا ملف: b" in lines(missing_clips=[1, 2])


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
                                 "slugs": ["lane-a", "lane-b"], "limit": 1, "min_priority": 0}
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


@pytest.fixture
def client(catalog, tmp_path, monkeypatch):
    import bcrypt
    from fastapi.testclient import TestClient

    from src import db
    engine = db.init_db(tmp_path / "abuhafs.db")
    monkeypatch.setattr(db, "init_db", lambda *a: engine)
    sys.modules.pop("src.dashboard_app", None)
    app = importlib.import_module("src.dashboard_app").app
    with db.get_session_factory(engine)() as s:
        s.add(db.User(email="t@example.com", password_hash=bcrypt.hashpw(b"pw", bcrypt.gensalt(4)).decode()))
        s.commit()
    yield TestClient(app, follow_redirects=False, headers={"accept": "text/html"})
    sys.modules.pop("src.dashboard_app", None)


PAGES = ("/", "/queue", "/inventory", "/inventory/lane-a")


def test_pages_need_login_and_escape_titles(client, tmp_path):
    for page in (*PAGES, "/catalog"):
        r = client.get(page)
        assert r.status_code == 303 and r.headers["location"].startswith("/login"), page
    client.post("/login", data={"email": "t@example.com", "password": "pw"})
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
    assert client.get("/catalog").headers["location"] == "/inventory"
    assert client.get("/inventory/nothing").status_code == 404
