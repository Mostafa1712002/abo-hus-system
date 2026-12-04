#!/usr/bin/env python3
"""Cron: move big media-library videos to the channel (unlisted) and off the disk.

Config block (config.json):
  "media_offload": {"enabled": false, "root": "/opt/abuhafs/media_library",
                    "min_size_mb": 200, "stable_hours": 6, "daily_cap": 3}
See src/media_offload.py for the rules. Usage: media_offload.py [--dry-run]
"""
from __future__ import annotations

import argparse
import fcntl
import logging
import os
import sys
from pathlib import Path

ROOT = Path(os.environ.get("ABUHAFS_ROOT", "/opt/abuhafs/youtube-auto-uploader"))
sys.path.insert(0, str(ROOT))

from src.config import Config  # noqa: E402
from src import media_offload as M  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("media_offload")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="print the ledger (tracked files and their state), no upload")
    args = ap.parse_args()

    cfg = Config(str(ROOT / "config.json"))
    mo = cfg.get("media_offload", default={}) or {}
    root = Path(mo.get("root", "/opt/abuhafs/media_library"))
    if args.dry_run:
        ledger = M.load_ledger(root)
        for key, e in ledger.items():
            print(f"  {e['state']:9} {e['size'] / 2 ** 20:8.0f} MB  {e['rel']}  {e.get('video_id') or ''}"
                  f"  {e.get('last_error') or ''}")
        return
    if not mo.get("enabled", False):
        print("media_offload disabled")
        return
    lock_path = root / ".offload" / "run.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock = open(lock_path, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)   # a long upload must not overlap the next tick
    except BlockingIOError:
        print("another media_offload run is busy")
        return

    from src.youtube_uploader import get_youtube_service, upload_video
    youtube = get_youtube_service(ROOT / "credentials" / "client_secret.json",
                                  ROOT / "credentials" / "token.json")
    yt = cfg.youtube

    def upload(path, title, description):
        return upload_video(youtube, video_path=path, title=title, description=description,
                            tags=[], category_id=yt.get("default_category_id", "27"),
                            privacy_status="unlisted",
                            made_for_kids=yt.get("made_for_kids", False))

    counts = M.run(root, youtube, upload,
                   min_size_mb=float(mo.get("min_size_mb", 200)),
                   stable_hours=float(mo.get("stable_hours", 6)),
                   daily_cap=int(mo.get("daily_cap", 3)))
    print(f"done: {counts}")


if __name__ == "__main__":
    main()
