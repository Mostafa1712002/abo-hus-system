#!/usr/bin/env python3
"""Put finished films in the queue (catalog_shorts, priority 1), in the order of the list.

usage: queue_films.py rows.json [--go]      without --go it only counts
Rows: yt (source video), series, clip_index, mp4, jpg, title, description, tags, bytes, hold.
hold = says nearly the same words as another film: kept as skipped, the dashboard can bring it back.
A film already in the table is left alone, so it can be run again.
"""
import json
import sqlite3
import sys
from pathlib import Path

DB = Path(__file__).resolve().parent.parent / "data" / "abuhafs.db"


def plan(con, rows):
    lessons = {r[0]: r for r in con.execute("SELECT youtube_id, id, reupload_yt_id, process_status FROM catalog_videos")}
    known = {r[0] for r in con.execute("SELECT mp4_path FROM catalog_shorts WHERE priority>=1")}
    out, counts = [], {"known": 0, "no file": 0, "no picture": 0, "no lecture": 0, "hold": 0}
    for r in rows:
        if r["mp4"] in known:
            counts["known"] += 1
            continue
        mp4 = Path(r["mp4"])
        if not mp4.is_file() or mp4.stat().st_size != r["bytes"]:
            counts["no file"] += 1
            continue
        lesson = lessons.get(r["yt"])
        ours = lesson[2] if lesson and lesson[3] == "uploaded" else None
        counts["no picture"] += not Path(r["jpg"]).is_file()
        counts["no lecture"] += not ours
        counts["hold"] += bool(r.get("hold"))
        out.append((lesson[1] if lesson else None, ours, f"https://youtu.be/{ours}" if ours else None, r["series"], r["clip_index"],
                    r["mp4"], r["jpg"], r["title"], r["description"], json.dumps(r["tags"], ensure_ascii=False),
                    "skipped" if r.get("hold") else "pending"))
    return out, counts


def main():
    con = sqlite3.connect(DB, timeout=60)
    rows, counts = plan(con, json.loads(Path(sys.argv[1]).read_text("utf-8")))
    print(len(rows), "to queue", counts)
    if "--go" in sys.argv:
        with con:
            con.executemany("INSERT INTO catalog_shorts (parent_catalog_id, parent_yt_id, parent_url, series, clip_index, mp4_path, "
                            "thumb_path, title, description, tags_json, status, priority, created_at) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?,?,1,datetime('now'))", rows)
        print("queued")


if __name__ == "__main__":
    main()
