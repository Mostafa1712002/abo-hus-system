"""The workers obey the dashboard's controls, and run as before when none is set."""
import os
import subprocess
import sys

import pytest
from conftest import REPO, new_schema, put

from src import controls


@pytest.fixture
def con(db, tmp_path):
    """The old schema: no priority on catalog_videos, no queue_controls."""
    rows = [("a", "downloaded"), ("b", "downloaded"), ("a", "pending"), ("b", "pending"),
            ("lane-1", "downloaded"), ("lane-1", "local"), ("lane-1", "local"), ("lane-2", "local")]
    for i, (slug, status) in enumerate(rows, 1):
        path = tmp_path / f"{i}.mp4"
        path.write_bytes(b"x")
        db.execute("INSERT INTO catalog_videos (id, youtube_id, title, series, series_slug, ord, download_status, "
                   "mp4_path) VALUES (?,?,?,?,?,?,?,?)",
                   (i, f"v{i}", f"t{i}", slug, slug, i, status, f"file://{path}" if status == "local" else str(path)))
    for i, priority in enumerate((0, 1, 1), 1):
        db.execute("INSERT INTO catalog_shorts (id, mp4_path, title, status, created_at, priority) "
                   "VALUES (?,?,?,'pending',?,?)", (i, f"/x/{i}.mp4", str(i), f"2026-01-{i:02d}", priority))
    db.commit()
    return db


def front(con, *ids):
    con.executemany("UPDATE catalog_videos SET priority=priority+1 WHERE id=?", [(i,) for i in ids])
    con.commit()


@pytest.mark.parametrize("schema", ("old", "new", "broken"))
def test_as_before_when_nothing_is_set(con, run, schema):
    if schema == "new":
        new_schema(con)
    if schema == "broken":
        con.execute("CREATE TABLE queue_controls (other TEXT)")
        con.commit()
    assert run("full", "--limit", "1") == [1]
    assert run("full", "--series", "lane-1") == [5]
    assert run("download", "--limit", "2") == ["v3", "v4"]
    assert run("shorts") == [2, 3, 1]
    assert run("shorts", "--min-priority", "1") == [2, 3]
    assert run("shorts", "--min-priority", "1", "--slot", "1") == [2, 3]
    assert run("shorts", "--min-priority", "1", "--slot", "2") == []


def test_catalog_pause_and_order(con, run):
    new_schema(con)
    front(con, 2)
    put(con, "paused:catalog")
    assert run("full", "--limit", "1") == []
    assert run("full", "--series", "lane-1") == [5]      # a lane has its own pause
    put(con, "paused:catalog", "0")
    assert run("full", "--limit", "1") == [2]


def test_download_order(con, run):
    new_schema(con)
    front(con, 4)
    assert run("download", "--limit", "2") == ["v4", "v3"]


def test_lane_pause_and_order(con, run):
    assert run("feed", "lane-1", "lane-2") == "lane-1"       # reuses the downloaded lesson
    new_schema(con)
    put(con, "paused:lane:lane-1")
    assert run("feed", "lane-1", "lane-2") == ""
    assert run("feed", "lane-2") == "lane-2"
    put(con, "paused:lane:lane-1", "0")
    front(con, 7)
    assert run("feed", "lane-1", "lane-2") == "lane-1"
    assert con.execute("SELECT download_status FROM catalog_videos WHERE id=7").fetchone()[0] == "downloaded"
    assert run("full", "--series", "lane-1", "--limit", "1") == [7]
    assert run("feed", "lane-1") == "lane-1"                 # the ready lesson 5, nothing more is pulled
    assert con.execute("SELECT download_status FROM catalog_videos WHERE id=6").fetchone()[0] == "local"


def test_films_pause_and_films_a_day(con, run):
    new_schema(con)
    for wanted in (1, 2, 3):
        put(con, "motion_per_day", str(wanted))
        for slot in (1, 2, 3):
            assert bool(run("shorts", "--min-priority", "1", "--slot", str(slot))) is (slot <= wanted)
    put(con, "paused:motion")
    assert run("shorts", "--min-priority", "1") == run("shorts", "--min-priority", "1", "--slot", "1") == []
    assert run("shorts") == [1]                              # the automatic run does not take films either
    assert run("shorts", "--short-id", "2") == [2]           # one clip asked for by hand
    put(con, "paused:motion", "0")
    put(con, "paused:clips")
    assert run("shorts") == [] and run("shorts", "--min-priority", "1") == [2, 3]


def test_a_bad_number_of_films_means_one(con):
    new_schema(con)
    for bad in ("", "0", "4", "x"):
        put(con, "motion_per_day", bad)
        assert controls.per_day(con) == 1


@pytest.mark.parametrize("state", ("no table", "paused", "resumed", "broken python"))
def test_feeder_script_obeys_pause(con, tmp_path, state):
    """The real shell script, with its folder replaced and the download worker a stub."""
    root = tmp_path / "root"
    for part in ("data", "venv/bin", "scripts", "logs"):
        (root / part).mkdir(parents=True)
    (root / "data" / "abuhafs.db").symlink_to(tmp_path / "abuhafs.db")
    (root / "src").mkdir()
    (root / "src" / "controls.py").write_text(
        "raise SystemExit(1)" if state == "broken python" else (REPO / "src" / "controls.py").read_text("utf-8"), "utf-8")
    (root / "venv/bin/python").symlink_to(sys.executable)
    (root / "scripts" / "catalog_download_worker.py").write_text("print('ran')")
    script = (REPO / "scripts" / "feed_and_advance.sh").read_text("utf-8")
    assert "/opt/abuhafs/youtube-auto-uploader" in script
    if state in ("paused", "resumed"):
        new_schema(con)
        put(con, "paused:downloads", "1" if state == "paused" else "0")
    con.execute("UPDATE catalog_videos SET download_status='failed' WHERE id=3")
    con.commit()
    subprocess.run(["bash", "-c", script.replace("/opt/abuhafs/youtube-auto-uploader", str(root))],
                   env={**os.environ, "PYTHONPATH": ""}, check=False)
    ran = (root / "logs" / "catalog_download.log").exists()
    status = con.execute("SELECT download_status FROM catalog_videos WHERE id=3").fetchone()[0]
    assert (ran, status) == ((False, "failed") if state == "paused" else (True, "pending"))
