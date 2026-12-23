"""Collect what the dashboard must not compute inside a request (du, crontab, MySQL, logs).

Writes data/dashboard/snapshot.json. Every source stands alone: when one fails, the last
value of its field is kept and "errors" gets the kind of failure. The file never holds a
command line, a log line or error output: those can carry keys.

Cron (hourly, from the repo root): 7 * * * *
Local run on copied data:
  dashboard_snapshot.py --db D --logs DIR --crontab crontab.txt --site site_videos.tsv --root DIR
"""
import argparse
import json
import os
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from src.overview import CAIRO, reason_text  # noqa: E402

UPLOAD_LOGS = ("catalog_full.log", "local_lanes.log")
QUEUE_SCRIPTS = ("catalog_full_worker.py", "local_lane.sh", "shorts_dispatcher.py", "feed_and_advance.sh")
SITE_FIELDS = ("id", "src_id", "cat_id", "category", "slug", "ord", "duration", "thumb", "title")
SITE_SQL = ("SELECT v.video_id, v.id, IFNULL(v.category_id,''), IFNULL(c.name,''), IFNULL(c.slug,''), "
            "IFNULL(v.`order`,0), IFNULL(v.duration,''), IFNULL(v.thumbnail,''), v.title FROM videos v "
            "LEFT JOIN categories c ON c.id=v.category_id "
            "WHERE v.deleted_at IS NULL AND v.video_id IS NOT NULL")

CRON = re.compile(r"^(#PAUSED\S*\s+)?((?:[\d*/,-]+\s+){5})(.+)$")
SLUG = re.compile(r"[a-z0-9][a-z0-9-]*")
DONE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\S* .*DONE (\S+) -> \S+")
DOWNLOAD = re.compile(r"^\s+([✓✗]) ([\w-]+)\s+(.*)")
LANE_DOWNLOAD = re.compile(r"^feed \S+ ord=\S+ loader\.to ([\w-]+)")


def run(cmd, timeout, check=True):
    return subprocess.run(cmd, capture_output=True, check=check, timeout=timeout,
                          stdin=subprocess.DEVNULL).stdout.decode("utf-8", "replace")


def log_lines(path):
    # split on \n only: catalog_full.log holds broken UTF-8 and other characters
    # that str.splitlines() treats as line ends
    with open(path, encoding="utf-8", errors="replace", newline="\n") as fh:
        yield from fh


def crontab_slots(text):
    """The queue lines as plain fields. A `# ...` line without PAUSED is an old line, not a queue."""
    slots = []
    for line in text.splitlines():
        m = CRON.match(line.strip())
        script = m and next((s for s in QUEUE_SCRIPTS if s in m[3]), None)
        if not script:
            continue
        slugs = []
        if script == "local_lane.sh":
            for word in m[3].split(script, 1)[1].split():
                if not SLUG.fullmatch(word):
                    break
                slugs.append(word)
        limit, minimum, slot = (re.search(rf"--{o}[ =](\d+)\b", m[3]) for o in ("limit", "min-priority", "slot"))
        slots.append({"paused": bool(m[1]), "times": m[2].split(), "script": script, "slugs": slugs,
                      "limit": int(limit[1]) if limit else 1, "min_priority": int(minimum[1]) if minimum else 0,
                      "slot": int(slot[1]) if slot else 0})
    return slots


def uploads_per_day(logs):
    """Lessons published per Cairo day; the log clock is UTC."""
    seen = {}
    for name in UPLOAD_LOGS:
        for line in log_lines(logs / name):
            m = DONE.match(line)
            if m:
                at = datetime.fromisoformat(m[1]).replace(tzinfo=timezone.utc)
                seen[m[2]] = at.astimezone(CAIRO).date().isoformat()
    return dict(sorted(Counter(seen.values()).items()))


def failing_downloads(logs):
    """{youtube_id: {count, reason}}: failures since the id last downloaded, in either log."""
    failing = {}

    def failed(yt, reason):
        failing[yt] = {"count": failing.get(yt, {}).get("count", 0) + 1, "reason": reason_text(reason)}

    for line in log_lines(logs / "catalog_download.log"):
        m = DOWNLOAD.match(line)
        if m and m[1] == "✓":
            failing.pop(m[2], None)
        elif m:
            failed(m[2], m[3])
    yt = None
    for line in log_lines(logs / "local_lanes.log"):
        if yt and line.startswith("loader.to failed"):
            failed(yt, line)
        elif yt:
            failing.pop(yt, None)
        m = LANE_DOWNLOAD.match(line)
        yt = m[1] if m else None
    return {k: v for k, v in failing.items() if v["count"] > 1}


def folder_sizes(root):
    dirs = sorted(str(p) for p in root.iterdir() if p.is_dir() and not p.is_symlink())
    if not dirs:
        return {}
    # du exits 1 when a temp file disappears while it counts; the sizes are still right
    out = run(["nice", "-n", "19", "du", "-s", "--apparent-size", "--block-size=1", *dirs], 30, check=False)
    if not out:
        raise RuntimeError("du printed nothing")
    return {Path(path).name: int(size) for size, path in (l.split("\t", 1) for l in out.splitlines())}


def query(db, sql):
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def missing_clips(db, root):
    if not root.is_dir():
        raise FileNotFoundError(root)
    return [i for i, path in query(db, "SELECT id, mp4_path FROM catalog_shorts WHERE status='pending' "
                                       "AND COALESCE(cut_on_post,0)=0")
            if not path or not Path(path.replace("/opt/abuhafs", str(root), 1)).exists()]


def mp4_seconds(path):
    """Length from the file's mvhd box: no ffprobe process per film."""
    with open(path, "rb") as fh:
        while len(head := fh.read(8)) == 8:
            size, kind = struct.unpack(">I4s", head)
            body = size - 8
            if size == 1:
                body = struct.unpack(">Q", fh.read(8))[0] - 16
            if kind == b"mvhd":
                box = fh.read(32)
                scale, length = struct.unpack(">IQ", box[20:32]) if box[0] else struct.unpack(">II", box[12:20])
                return round(length / scale)
            if kind != b"moov":          # moov holds mvhd: step into it, over everything else
                if body < 0:
                    break
                fh.seek(body, 1)
    raise ValueError("no mvhd box")


def film_seconds(db, root, known):
    """{film id: seconds}. A film's file is deleted once it is published, so its length is kept."""
    out = dict(known)
    for i, path in query(db, "SELECT id, mp4_path FROM catalog_shorts WHERE priority>=1 AND status<>'posted'"):
        if str(i) not in out:
            try:
                out[str(i)] = mp4_seconds((path or "").replace("/opt/abuhafs", str(root), 1))
            except (OSError, ValueError, struct.error, ZeroDivisionError):
                pass                     # missing_clips reports a film without its file
    return out


def ask_youtube(ids, key):
    url = "https://www.googleapis.com/youtube/v3/videos?" + urllib.parse.urlencode(
        {"part": "statistics", "id": ",".join(ids), "maxResults": 50, "key": key})
    with urllib.request.urlopen(url, timeout=15) as reply:
        return json.load(reply)


def views(db, config):
    """{our video id: views} for every published film and the lessons of the last 60 days."""
    key = json.loads(config.read_text("utf-8"))["youtube_data_api_key"]
    ids = [r[0] for r in query(db, "SELECT yt_short_id FROM catalog_shorts WHERE priority>=1 AND status='posted' "
                                   "AND yt_short_id<>'' UNION SELECT reupload_yt_id FROM catalog_videos "
                                   "WHERE process_status='uploaded' AND reupload_yt_id<>'' "
                                   "AND updated_at>=datetime('now','-60 days')")]
    return {item["id"]: int(item["statistics"].get("viewCount", 0))
            for n in range(0, len(ids), 50) for item in ask_youtube(ids[n:n + 50], key)["items"]}


def site_videos(text):
    rows = (line.split("\t") for line in text.split("\n"))
    return [dict(zip(SITE_FIELDS, r)) for r in rows if len(r) == len(SITE_FIELDS)]


def not_in_catalog(videos, db):
    known = {i for pair in query(db, "SELECT youtube_id, reupload_yt_id FROM catalog_videos") for i in pair}
    return [v for v in videos if v["id"] not in known]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", type=Path, default=REPO / "data" / "abuhafs.db")
    ap.add_argument("--logs", type=Path, default=REPO / "logs")
    ap.add_argument("--root", type=Path, default=Path("/opt/abuhafs"), help="folder whose sizes are shown")
    ap.add_argument("--crontab", type=Path, help="text file instead of `crontab -l`")
    ap.add_argument("--site", type=Path, help="tsv file instead of the site database")
    ap.add_argument("--config", type=Path, default=REPO / "config.json", help="holds the YouTube key")
    ap.add_argument("--out", type=Path, default=REPO / "data" / "dashboard" / "snapshot.json")
    a = ap.parse_args()

    def slots():
        found = crontab_slots(a.crontab.read_text("utf-8") if a.crontab else run(["crontab", "-l"], 10))
        if not found:
            raise ValueError("no queue lines in crontab")
        return found

    def site():
        text = a.site.read_text("utf-8") if a.site else run(
            ["mysql", "-N", "--default-character-set=utf8mb4", "abuhafs_info", "-e", SITE_SQL], 15)
        videos = site_videos(text)
        if not videos:
            raise ValueError("site list is empty")
        return not_in_catalog(videos, a.db)

    def disk():
        d = shutil.disk_usage(a.root)
        return {"total": d.total, "used": d.used, "free": d.free}

    sources = {
        "slots": slots,
        "disk": disk,
        "folders": lambda: folder_sizes(a.root),
        "uploads_per_day": lambda: uploads_per_day(a.logs),
        "failing": lambda: failing_downloads(a.logs),
        "missing_clips": lambda: missing_clips(a.db, a.root),
        "site_only": site,
        "film_seconds": lambda: film_seconds(a.db, a.root, last.get("film_seconds") or {}),
        "views": lambda: views(a.db, a.config),
    }
    try:
        last = json.loads(a.out.read_text("utf-8"))
    except (OSError, ValueError):
        last = {}
    snap = {field: last[field] for field in sources if field in last}
    snap["errors"] = {}
    for field, collect in sources.items():
        try:
            snap[field] = collect()
        except Exception as e:
            snap["errors"][field] = type(e).__name__      # its text can hold the command and its output
    snap["generated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")

    a.out.parent.mkdir(parents=True, exist_ok=True)
    tmp = a.out.with_name(a.out.name + ".tmp")
    tmp.unlink(missing_ok=True)
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640), "w", encoding="utf-8") as fh:
        os.fchmod(fh.fileno(), 0o640)
        json.dump(snap, fh, ensure_ascii=False)
    os.replace(tmp, a.out)
    for field, error in snap["errors"].items():
        print(f"{snap['generated_at']} {field}: {error}")


if __name__ == "__main__":
    main()
