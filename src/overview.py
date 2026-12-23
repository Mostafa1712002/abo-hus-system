"""What the dashboard pages show: buckets, queues, the coming slots and the alerts.

Pure functions over catalog rows + data/dashboard/{snapshot,pc}.json. `now` is always passed in.
The database is opened read-only. Queue order must stay equal to the workers' own
(catalog_full_worker.main, local_feed.main, shorts_dispatcher.main); tests/test_overview.py checks it.
"""
from __future__ import annotations

import json
import re
import shlex
import sqlite3
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
CAIRO = ZoneInfo("Africa/Cairo")
GB = 1024 ** 3

BUCKETS = {
    "published": "منشور",
    "ready": "جاهز للنشر",
    "archive": "في الأرشيف",
    "source": "على القناة المصدر فقط",
    "skipped": "مستبعد",
}
STUCK_AFTER = 3        # failed downloads in a row
LOW_READY = 3          # the feeder refills below 5, so 4 is normal between two runs
LOW_DISK = 20 * GB
STALE_AFTER = timedelta(hours=3)
RATE_DAYS = 14


# --- Reading ----------------------------------------------------------------
def read_rows(db: Path | None = None) -> tuple[list[dict], list[dict]]:
    """(catalog videos in the workers' order, pending Shorts in the dispatcher's order)."""
    con = sqlite3.connect(f"file:{db or DATA_DIR / 'abuhafs.db'}?mode=ro", uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        videos = con.execute(
            "SELECT id, youtube_id, youtube_url, title, series, series_slug, ord, download_status, "
            "process_status, reupload_yt_id, download_error, downloaded_at, download_quality "
            "FROM catalog_videos ORDER BY series_slug, ord, id").fetchall()
        clips = con.execute(
            "SELECT id, title, series, priority FROM catalog_shorts WHERE status='pending' "
            "ORDER BY priority DESC, created_at ASC, id ASC").fetchall()
    finally:
        con.close()
    return [dict(r) for r in videos], [dict(r) for r in clips]


def read_json(name: str) -> dict:
    try:
        data = json.loads((DATA_DIR / "dashboard" / name).read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


# --- Have / do not have -----------------------------------------------------
def bucket(row: dict) -> str:
    if row["process_status"] == "uploaded":
        return "published"
    if row["process_status"] == "skipped":
        return "skipped"
    if row["download_status"] == "downloaded":
        return "ready"
    if row["download_status"] == "local":
        return "archive"
    return "source"


def count_buckets(videos: list[dict]) -> dict:
    counts = Counter(bucket(v) for v in videos)
    return {b: counts[b] for b in BUCKETS}


def per_series(videos: list[dict]) -> list[dict]:
    groups: dict = {}
    for v in videos:
        groups.setdefault(v["series_slug"], []).append(v)
    out = [{"slug": slug, "name": rows[0]["series"] or slug, "total": len(rows), "counts": count_buckets(rows)}
           for slug, rows in groups.items()]
    return sorted(out, key=lambda s: -s["total"])


# --- Queues -----------------------------------------------------------------
_CRON = re.compile(r"^(#PAUSED\S*\s+)?((?:[\d*/,-]+\s+){5})(.+)$")


def parse_queues(crontab: list[str]) -> list[dict]:
    """Queues in the order they are shown. A plain `# ...` line is an old line, not a paused queue."""
    found: dict = {}
    for line in crontab:
        m = _CRON.match(line)
        if not m:
            continue
        paused, times, command = bool(m[1]), m[2].split(), m[3]
        slugs: tuple = ()
        limit = re.search(r"--limit[ =](\d+)", command)
        if "local_lane.sh" in command:
            kind = "lane"
            slugs = tuple(shlex.split(command.split("local_lane.sh", 1)[1].split(">", 1)[0]))
        elif "catalog_full_worker.py" in command:
            kind = "catalog"
        elif "feed_and_advance.sh" in command:
            kind = "downloads"
        elif "shorts_dispatcher.py" in command:
            minimum = re.search(r"--min-priority[ =](\d+)", command)
            kind = "motion" if minimum and int(minimum[1]) > 0 else "clips"
        else:
            continue
        q = found.setdefault((kind, slugs), {"kind": kind, "slugs": slugs, "active": [], "paused": True})
        if not paused:
            q["paused"] = False
            q["active"].append((times, int(limit[1]) if limit else 1))
    order = ("catalog", "lane", "motion", "clips", "downloads")
    queues = sorted(found.values(), key=lambda q: order.index(q["kind"]))
    names = {"catalog": "الكتالوج العام", "motion": "مقاطع الموشن", "clips": "المقاطع القصيرة",
             "downloads": "التحميل"}
    lanes = 0
    for q in queues:
        lanes += q["kind"] == "lane"
        q["name"] = names.get(q["kind"]) or f"الأرشيف {lanes}"
    return queues


def _field(spec: str, value: int, low: int) -> bool:
    for part in spec.split(","):
        span, _, step = part.partition("/")
        first, _, last = span.partition("-")
        if span == "*":
            start, end = low, 99
        else:
            start = int(first)
            end = int(last) if last else (99 if step else start)
        if start <= value <= end and (value - start) % int(step or 1) == 0:
            return True
    return False


def cron_match(times: list[str], at: datetime) -> bool:
    minute, hour, dom, month, dow = times
    if not (_field(minute, at.minute, 0) and _field(hour, at.hour, 0) and _field(month, at.month, 1)):
        return False
    weekday = at.isoweekday() % 7
    day = _field(dom, at.day, 1)
    week = _field(dow, weekday, 0) or (weekday == 0 and _field(dow, 7, 0))
    # cron: when both day fields are restricted, either one is enough
    return (day or week) if "*" not in (dom[0], dow[0]) else (day and week)


def _lane_rows(videos: list[dict], slugs: tuple) -> list[dict]:
    """Rows a lane still has to publish, next one first."""
    out = []
    for slug in slugs:
        rows = [v for v in videos if v["series_slug"] == slug and v["process_status"] == "pending"]
        out += [v for v in rows if v["download_status"] == "downloaded"]
        out += [v for v in rows if v["download_status"] in ("local", "source", "broken")]
    return out


def queue_rows(q: dict, videos: list[dict], clips: list[dict]) -> list[dict]:
    """Items of one queue in the order its worker takes them."""
    if q["kind"] == "lane":
        return _lane_rows(videos, q["slugs"])
    if q["kind"] == "motion":
        return [c for c in clips if c["priority"] >= 1]
    if q["kind"] == "clips":
        return [c for c in clips if c["priority"] < 1]
    pending = [v for v in videos if v["process_status"] == "pending"]
    if q["kind"] == "downloads":
        # the feeder puts failed rows back to pending before every run
        return [v for v in pending if v["download_status"] in ("pending", "failed")]
    return [v for v in pending if v["download_status"] == "downloaded"]


def coming_slots(queues: list[dict], videos: list[dict], clips: list[dict], now: datetime,
                 hours: int = 24) -> list[dict]:
    """Every upload slot of the next `hours`, each with the item it takes (None = nothing ready)."""
    videos, clips = list(videos), list(clips)
    start = now.astimezone(timezone.utc).replace(second=0, microsecond=0) + timedelta(minutes=1)
    uploads = [q for q in queues if q["kind"] != "downloads"]
    slots = []
    for minute in range(hours * 60):
        at = start + timedelta(minutes=minute)
        for q in uploads:
            for times, limit in q["active"]:
                if not cron_match(times, at):
                    continue
                for n in range(limit):
                    # without --min-priority the dispatcher takes the hand-made clips first too
                    rows = clips if q["kind"] == "clips" else queue_rows(q, videos, clips)
                    item = rows[0] if rows else None
                    if item and item.get("download_status") == "broken":
                        item = None        # a damaged file holds its lane
                    if item is None and n:
                        break
                    slots.append({"at": at, "queue": q["name"], "kind": q["kind"], "item": item})
                    pool = clips if q["kind"] in ("motion", "clips") else videos
                    if item:
                        pool.remove(item)
    return slots


def slots_per_day(q: dict, now: datetime) -> int:
    start = now.astimezone(timezone.utc).replace(second=0, microsecond=0)
    return sum(limit for times, limit in q["active"] for m in range(1440)
               if cron_match(times, start + timedelta(minutes=m)))


# --- Rate -------------------------------------------------------------------
def last_days(per_day: dict, now: datetime, days: int = RATE_DAYS) -> list[dict]:
    today = now.astimezone(CAIRO).date()
    return [{"date": d, "count": per_day.get(d.isoformat(), 0)}
            for d in (today - timedelta(days=i) for i in range(days - 1, -1, -1))]


def days_left(remaining: int, per_day: dict, now: datetime) -> int | None:
    """Days to publish what is left at the pace of the last full RATE_DAYS days."""
    done = sum(d["count"] for d in last_days(per_day, now, RATE_DAYS + 1)[:-1])
    return -(-remaining * RATE_DAYS // done) if done else None


# --- Alerts -----------------------------------------------------------------
_SOURCES = {"crontab": "المواعيد", "disk": "المساحة", "folders": "أحجام المجلدات",
            "uploads_per_day": "النشر اليومي", "failing": "أخطاء التحميل",
            "missing_clips": "ملفات المقاطع", "site_only": "فيديوهات الموقع"}


def stuck_downloads(videos: list[dict], snap: dict) -> list[dict]:
    failing = snap.get("failing") or {}
    return [{**v, **failing[v["youtube_id"]]} for v in videos
            if bucket(v) == "source" and failing.get(v["youtube_id"], {}).get("count", 0) >= STUCK_AFTER]


def last_download(videos: list[dict]) -> datetime | None:
    """Last video that came from YouTube ('local' rows are only moved out of the archive)."""
    times = [v["downloaded_at"] for v in videos if v["downloaded_at"] and v["download_quality"] != "local"]
    return datetime.fromisoformat(max(times)).replace(tzinfo=timezone.utc) if times else None


def alerts(videos: list[dict], clips: list[dict], queues: list[dict], snap: dict, now: datetime) -> list[str]:
    out = []
    made = snap.get("generated_at")
    if not made:
        out.append("لا توجد بيانات عن المواعيد والمساحة")
    elif now - datetime.fromisoformat(made) > STALE_AFTER:
        out.append(f"آخر تحديث للبيانات: {cairo_time(datetime.fromisoformat(made), now)}")
    failed = [_SOURCES[f] for f in snap.get("errors") or {} if f in _SOURCES]
    if failed:
        out.append("تعذّر تحديث: " + "، ".join(failed))

    free = (snap.get("disk") or {}).get("free")
    if free is not None and free < LOW_DISK:
        out.append(f"المساحة الفارغة على السيرفر: {gb(free)}")

    out += [f"فيديو واقف في التحميل: {clean(v['title'])}" for v in stuck_downloads(videos, snap)]
    out += [f"فيديو فشل نشره: {clean(v['title'])}" for v in videos if v["process_status"] == "failed"]
    missing = set(snap.get("missing_clips") or ())
    out += [f"مقطع بلا ملف: {clean(c['title'])}" for c in clips if c["priority"] >= 1 and c["id"] in missing]

    running = [q for q in queues if not q["paused"]]
    empty = [q["name"] for q in running if q["kind"] in ("lane", "motion") and not queue_rows(q, videos, clips)]
    if empty:
        out.append("قوائم فارغة: " + "، ".join(empty))
    for q in running:
        if q["kind"] == "catalog":
            ready = len(queue_rows(q, videos, clips))
            if ready < LOW_READY:
                out.append(f"الدروس الجاهزة للنشر في الكتالوج العام: {ready}")
    return out


# --- Text -------------------------------------------------------------------
def clean(text: str | None) -> str:
    return " ".join((text or "").split())


def gb(size: float) -> str:
    return f"{size / GB:.1f} ج.ب"


def counted(n: int, one: str, two: str, few: str, many: str) -> str:
    """Arabic number agreement: 1 يوم واحد, 2 يومان, 3-10 أيام, 11-99 يومًا, 100 يوم."""
    if n == 1:
        return f"{one} واحد"
    if n == 2:
        return two
    rest = n % 100
    return f"{n:,} {few if 3 <= rest <= 10 else many if rest >= 11 else one}"


def days_text(n: int) -> str:
    return counted(n, "يوم", "يومان", "أيام", "يومًا")


def clock(at: datetime) -> str:
    at = at.astimezone(CAIRO)
    return f"{at.hour % 12 or 12}:{at:%M} {'ص' if at.hour < 12 else 'م'}"


WEEKDAYS = ("الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد")


def day_name(at: datetime, now: datetime) -> str:
    day, today = at.astimezone(CAIRO).date(), now.astimezone(CAIRO).date()
    near = {0: "اليوم", 1: "غدًا", -1: "أمس"}.get((day - today).days)
    return near or f"{WEEKDAYS[day.weekday()]} {day.day}/{day.month}"


def cairo_time(at: datetime, now: datetime) -> str:
    return f"{day_name(at, now)} {clock(at)}"


def reason_text(raw: str | None) -> str:
    raw = raw or ""
    for needle, label in (("not a bot", "يوتيوب يطلب تسجيل الدخول"), ("not available", "غير متاح على يوتيوب"),
                          ("Private video", "فيديو خاص"), ("damaged audio", "الصوت تالف"),
                          ("already on our channel", "موجود على القناة")):
        if needle in raw:
            return label
    return ""


def video_link(row: dict) -> str:
    """Our upload when published, else the source video. Archive rows can have neither."""
    if row["reupload_yt_id"]:
        return f"https://www.youtube.com/watch?v={row['reupload_yt_id']}"
    url = row["youtube_url"] or ""
    return url if url.startswith("https://") else ""
