#!/usr/bin/env python3
"""Pull an offloaded media-library video back from YouTube.

Usage: media_pull.py <original file name | video id> [--to DIR]
Default DIR = the folder the file was offloaded from. Uses the catalog download helper.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(os.environ.get("ABUHAFS_ROOT", "/opt/abuhafs/youtube-auto-uploader"))
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

from src import media_offload as M  # noqa: E402


def find(root: Path, what: str) -> dict:
    hits = [i for i in M.offloaded_items(root) if what in (i["name"], i["video_id"])]
    if len(hits) != 1:
        raise SystemExit(f"{len(hits)} offloaded items match {what!r}")
    return hits[0]


def pull(root: Path, what: str, to: Path | None = None, download=None) -> Path:
    if download is None:
        from catalog_download_worker import loader_download as download
    item = find(root, what)
    dest_dir = Path(to) if to else Path(item["sidecar"]).parent
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / Path(item["name"]).with_suffix(".mp4").name
    if dest.exists():
        raise SystemExit(f"already there: {dest}")
    try:
        download(item["video_id"], dest, "1080")
    except BaseException:
        dest.unlink(missing_ok=True)
        for frag in dest.parent.glob(dest.stem + ".f*"):
            frag.unlink(missing_ok=True)
        raise
    return dest


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("what", help="original file name or YouTube video id")
    ap.add_argument("--to", help="target folder (default: where it was)")
    args = ap.parse_args()
    from src.config import Config
    cfg = Config(str(ROOT / "config.json"))
    root = Path((cfg.get("media_offload", default={}) or {}).get("root", "/opt/abuhafs/media_library"))
    print(pull(root, args.what, Path(args.to) if args.to else None))


if __name__ == "__main__":
    main()
