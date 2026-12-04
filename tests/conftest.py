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
