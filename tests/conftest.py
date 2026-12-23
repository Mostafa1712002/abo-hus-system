"""Shared test setup: point the scripts at this checkout and a throw-away DB.

Nothing here talks to YouTube, Facebook, Telegram, Google or any AI service: every
network call the code under test could make is replaced in the tests themselves.
"""
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
os.environ.setdefault("ABUHAFS_ROOT", str(REPO))
sys.path[:0] = [str(REPO), str(REPO / "scripts")]

CATALOG_VIDEOS = """
CREATE TABLE catalog_videos (
    id INTEGER PRIMARY KEY AUTOINCREMENT, src_id INTEGER, youtube_id TEXT UNIQUE NOT NULL,
    youtube_url TEXT, title TEXT, cat_id INTEGER, series TEXT, series_slug TEXT,
    ord INTEGER DEFAULT 0, duration INTEGER, thumb TEXT,
    download_status TEXT DEFAULT 'pending', mp4_path TEXT, download_bytes INTEGER,
    download_quality TEXT, downloaded_at DATETIME, download_error TEXT,
    process_status TEXT DEFAULT 'pending', reupload_yt_id TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP)
"""


class FakeCfg:
    """The bits of src.config.Config the worker and dispatcher read."""

    def __init__(self, tmp: Path, **shorts):
        self.shorts = {"enabled": True, "output_aspect": "9:16", "burn_subtitles": True,
                       "subtitle_font_size": 48, "word_level_captions": False,
                       "caption_font_name": "Noto Sans Arabic",
                       "materialize_dir": str(tmp / "work"), **shorts}
        self.youtube = {"default_tags": ["t"], "default_category_id": "27"}
        self.paths = {"output_thumbnails": str(tmp / "thumbs"), "output_srt": str(tmp / "srt")}
        self.thumbnail = {}
        self.channel_branding = {}
        self.project_root = REPO
        self.gemini_api_key = "unused-in-tests"
        self._data = {"shorts": self.shorts}

    def get(self, *keys, default=None):
        node = self._data
        for k in keys:
            if not isinstance(node, dict) or k not in node:
                return default
            node = node[k]
        return node


@pytest.fixture
def db(tmp_path):
    con = sqlite3.connect(str(tmp_path / "abuhafs.db"))
    con.row_factory = sqlite3.Row
    con.execute(CATALOG_VIDEOS)
    import shorts_dispatcher
    shorts_dispatcher.ensure_shorts_table(con)
    yield con
    con.close()


def new_schema(con):
    """What the dashboard adds to the database with its first control."""
    con.execute("ALTER TABLE catalog_videos ADD COLUMN priority INTEGER NOT NULL DEFAULT 0")
    con.execute("CREATE TABLE queue_controls (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    con.commit()


def put(con, key, value="1"):
    con.execute("INSERT OR REPLACE INTO queue_controls (key, value) VALUES (?,?)", (key, value))
    con.commit()


@pytest.fixture
def run(monkeypatch, tmp_path, capsys):
    """run("full", flags) -> what that worker's real main() took. Publishing and downloading are fakes."""
    import catalog_download_worker as download
    import catalog_full_worker as full
    import local_feed as feed
    import shorts_dispatcher as shorts
    took = []
    for module in (download, full, feed, shorts):
        monkeypatch.setattr(module, "DB", tmp_path / "abuhafs.db")
    monkeypatch.setattr(feed, "WORKSPACE", tmp_path / "ws")
    monkeypatch.setattr(feed, "loader_download", lambda yt, dest: dest.write_bytes(b"x") and {"bytes": 1})
    monkeypatch.setattr(download, "WORKSPACE", tmp_path / "ws")
    monkeypatch.setattr(download, "loader_download", lambda yt, out, fmt: took.append(yt) or {"bytes": 1})
    monkeypatch.setattr(download, "free_gb", lambda p: 99)
    monkeypatch.setattr(download.time, "sleep", lambda *_: None)
    monkeypatch.setattr(full, "Config", lambda *_: FakeCfg(tmp_path))
    monkeypatch.setattr(full, "GeminiGenerator", lambda **_: None)
    monkeypatch.setattr(full, "get_youtube_service", lambda *_: None)
    monkeypatch.setattr(full, "process_video", lambda c, y, g, r, **k: took.append(r["id"]) or {"main_id": f"new-{r['id']}"})
    monkeypatch.setattr(shorts, "Config", lambda *_: FakeCfg(tmp_path))
    monkeypatch.setattr(shorts, "review_short", lambda r: {"verdict": "ready", "score": 9.9})
    monkeypatch.setattr(shorts, "get_youtube_service", lambda *_: None)
    monkeypatch.setattr(shorts, "run_queue", lambda c, y, con, rows, **k:
                        took.extend(r["id"] for r in rows) or (0, 0, 0, 0))
    modules = {"full": full, "download": download, "shorts": shorts, "feed": feed}

    def go(name, *flags):
        took.clear()
        capsys.readouterr()
        monkeypatch.setattr(sys, "argv", [name, *flags])
        modules[name].main()
        return capsys.readouterr().out.strip() if name == "feed" else list(took)
    return go


def make_video(path: Path, seconds: float = 10, size: str = "640x360") -> Path:
    """Small real test video (colour bars + tone) made locally with ffmpeg."""
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc=size={size}:rate=25",
         "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100", "-t", str(seconds),
         "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(path)],
        check=True)
    return path


def probe(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=codec_name,width,height:format=duration,format_name", "-of",
         "default=noprint_wrappers=1", str(path)], capture_output=True, text=True, check=True)
    d = dict(line.split("=", 1) for line in out.stdout.split())
    d["line"] = out.stdout.replace("\n", " ").strip()
    return d


SRT = """1
00:00:01,000 --> 00:00:03,000
بسم الله الرحمن الرحيم

2
00:00:03,000 --> 00:00:05,500
الحمد لله رب العالمين

3
00:00:06,000 --> 00:00:08,000
والصلاة والسلام على رسول الله
"""
