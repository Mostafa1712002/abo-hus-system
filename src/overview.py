"""What the dashboard pages show: buckets, queues, the coming slots and the alerts.

Pure functions over catalog rows + data/dashboard/{snapshot,pc}.json. `now` is always passed in.
The database is opened read-only. Queue order must stay equal to the workers' own
(catalog_full_worker.main, local_feed.main, shorts_dispatcher.main); tests/test_overview.py checks it.
What the user set (pause, order, films a day) is read live from the database, never from the snapshot.
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import unicodedata
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

from src import controls

logger = logging.getLogger(__name__)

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
@contextmanager
def connect():
    con = sqlite3.connect(f"file:{DATA_DIR / 'abuhafs.db'}?mode=ro", uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        yield con
    finally:
        con.close()


def rows(con: sqlite3.Connection) -> tuple[list[dict], list[dict]]:
    """(catalog videos in the workers' order, pending Shorts in the dispatcher's order)."""
    first = controls.by_priority(con)
    videos = con.execute(
        "SELECT id, youtube_id, youtube_url, title, series, series_slug, ord, download_status, "
        f"process_status, reupload_yt_id, download_error, downloaded_at, download_quality, "
        f"{'priority' if first else '0 AS priority'} "
        f"FROM catalog_videos ORDER BY {first}series_slug, ord, id").fetchall()
    clips = con.execute(
        "SELECT id, title, series, priority FROM catalog_shorts WHERE status='pending' "
        "ORDER BY priority DESC, created_at ASC, id ASC").fetchall()
    return [dict(r) for r in videos], [dict(r) for r in clips]


def read_rows() -> tuple[list[dict], list[dict]]:
    with connect() as con:
        return rows(con)


def user_controls(con: sqlite3.Connection) -> dict:
    """{key: value} of queue_controls; empty while nothing was ever set."""
    try:
        return dict(con.execute("SELECT key, value FROM queue_controls").fetchall())
    except sqlite3.OperationalError:
        return {}


FILM_STATES = {"waiting": "تنتظر", "published": "منشورة", "skipped": "مستبعدة", "failed": "فشل نشرها"}
_FILM_STATE = {"pending": "waiting", "posted": "published", "failed": "failed"}


def films(con: sqlite3.Connection) -> list[dict]:
    """Every motion film: the waiting ones in the order they go out, the published ones newest first."""
    found = [dict(r) for r in con.execute(
        "SELECT s.id, s.title, s.series, s.status, s.priority, s.mp4_path, s.thumb_path, s.yt_short_id, s.posted_at, "
        "s.parent_url, v.title AS lesson FROM catalog_shorts s LEFT JOIN catalog_videos v ON v.id=s.parent_catalog_id "
        "WHERE s.priority>=1 ORDER BY s.priority DESC, s.created_at, s.id")]
    for f in found:
        f["state"] = _FILM_STATE.get(f["status"], "skipped")
    published = sorted((f for f in found if f["state"] == "published"), key=lambda f: f["posted_at"] or "", reverse=True)
    return [f for f in found if f["state"] != "published"] + published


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
    out = [{"slug": slug, "name": found[0]["series"] or slug, "total": len(found), "counts": count_buckets(found)}
           for slug, found in groups.items()]
    return sorted(out, key=lambda s: -s["total"])


# --- Queues -----------------------------------------------------------------
_KINDS = {"catalog_full_worker.py": "catalog", "local_lane.sh": "lane", "feed_and_advance.sh": "downloads"}


def parse_queues(slots: list[dict], user: dict | None = None) -> list[dict]:
    """Group the snapshot's slots into queues, in the order they are shown.

    `cron_off`: stopped in crontab, only a person with server access can start it.
    `paused`: that, or stopped by the user on the dashboard (`user` = user_controls()).
    """
    user, found = user or {}, {}
    films_a_day = controls.film_count(user.get("motion_per_day"))
    for s in slots:
        kind = _KINDS.get(s["script"]) or ("motion" if s["min_priority"] > 0 else "clips")
        key = f"lane:{s['slugs'][0]}" if s["slugs"] else kind
        q = found.setdefault(key, {"key": key, "kind": kind, "slugs": tuple(s["slugs"]), "active": [],
                                   "cron_off": True})
        if not s["paused"]:
            q["cron_off"] = False
            if s.get("slot", 0) <= films_a_day:
                q["active"].append((s["times"], s["limit"]))
    for q in found.values():
        q["paused"] = q["cron_off"] or user.get(f"paused:{q['key']}") == "1"
        if q["paused"]:
            q["active"] = []
        # without --min-priority the dispatcher takes the films first too, unless they are paused
        q["films_too"] = q["kind"] == "clips" and user.get("paused:motion") != "1"
    order = ("catalog", "lane", "motion", "clips", "downloads")
    queues = sorted(found.values(), key=lambda q: order.index(q["kind"]))
    names = {"catalog": "الكتالوج العام", "motion": "الأفلام", "clips": "المقاطع القصيرة",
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
        found = [v for v in videos if v["series_slug"] == slug and v["process_status"] == "pending"
                 and v["download_status"] in ("downloaded", "local", "source", "broken")]
        out += sorted(found, key=lambda v: (-v["priority"], v["download_status"] != "downloaded"))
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
                    waiting = clips if q["films_too"] else queue_rows(q, videos, clips)
                    item = waiting[0] if waiting else None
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
_SOURCES = {"slots": "المواعيد", "disk": "المساحة", "folders": "أحجام المجلدات",
            "uploads_per_day": "النشر اليومي", "failing": "أخطاء التحميل",
            "missing_clips": "ملفات الأفلام", "site_only": "فيديوهات الموقع", "views": "المشاهدات",
            "film_seconds": "مدد الأفلام"}


def stuck_downloads(videos: list[dict], snap: dict) -> list[dict]:
    failing = snap.get("failing") or {}
    return [{**v, **failing[v["youtube_id"]]} for v in videos
            if bucket(v) == "source" and failing.get(v["youtube_id"], {}).get("count", 0) >= STUCK_AFTER]


def last_download(videos: list[dict]) -> datetime | None:
    """Last video that came from YouTube ('local' rows are only moved out of the archive)."""
    times = [v["downloaded_at"] for v in videos if v["downloaded_at"] and v["download_quality"] != "local"]
    return datetime.fromisoformat(max(times)).replace(tzinfo=timezone.utc) if times else None


def alerts(videos: list[dict], clips: list[dict], queues: list[dict], snap: dict, now: datetime,
           shown_films: list[dict] = ()) -> list[tuple[str, str]]:
    """(line, page where it is dealt with), the worst first."""
    out = []

    def add(text: str, page: str = "") -> None:
        out.append((text, page))

    def lesson(v: dict) -> str:
        return f"/inventory/{quote(v['series_slug'] or '', safe='')}#v{v['id']}"
    made = snap.get("generated_at")
    if not made:
        add("لا توجد بيانات عن المواعيد والمساحة")
    elif now - datetime.fromisoformat(made) > STALE_AFTER:
        add(f"آخر تحديث للبيانات: {cairo_time(datetime.fromisoformat(made), now)}")
    failed = [_SOURCES[f] for f in snap.get("errors") or {} if f in _SOURCES]
    if failed:
        add("تعذّر تحديث: " + "، ".join(failed))

    free = (snap.get("disk") or {}).get("free")
    if free is not None and free < LOW_DISK:
        add(f"المساحة الفارغة على السيرفر: {gb(free)}")

    for v in videos:
        if v["process_status"] == "failed":
            add(f"فيديو فشل نشره: {clean(v['title'])}", lesson(v))
    for f in shown_films:
        if f["state"] == "failed":
            add(f"فيلم فشل نشره: {clean(f['title'])}", "/films?state=failed")
    for v in stuck_downloads(videos, snap):
        add(f"فيديو واقف في التحميل: {clean(v['title'])}", lesson(v))
    missing = set(snap.get("missing_clips") or ())
    for c in clips:
        if c["priority"] >= 1 and c["id"] in missing:
            add(f"فيلم بلا ملف: {clean(c['title'])}", "/films")

    running = [q for q in queues if not q["paused"]]
    empty = [q["name"] for q in running if q["kind"] in ("lane", "motion") and not queue_rows(q, videos, clips)]
    if empty:
        add("قوائم فارغة: " + "، ".join(empty), "/queue")
    for q in running:
        if q["kind"] == "catalog":
            ready = len(queue_rows(q, videos, clips))
            if ready < LOW_READY:
                add(f"الدروس الجاهزة للنشر في الكتالوج العام: {ready}", "/queue")
    return out


# --- Site videos in no queue ---------------------------------------------------
_COMMON = {"شرح", "كتاب", "من", "في", "الي", "للامام", "الامام", "الشيخ", "لفضيله"}


def plain(text: str | None) -> str:
    """For matching only: no harakat, one form of alef, ya and ta marbuta."""
    text = "".join(c for c in unicodedata.normalize("NFD", text or "") if not unicodedata.combining(c))
    return re.sub("[أإآٱ]", "ا", text.replace("ـ", "")).replace("ى", "ي").replace("ة", "ه").lower()


def _numbers(title: str | None) -> list[int]:
    return [int(n) for n in re.findall(r"\d+", title or "")]


def site_rows(site_only: list[dict], videos: list[dict], queues: list[dict]) -> list[dict]:
    """Site videos that are still in no queue, in lesson order, each with where it would go.

    `add`: it can be queued. `same`: the series already has a lesson with this number. Lessons published from
    our own files carry made-up ids (L-...), so the video id alone would let the same lesson out twice.
    """
    known = {i for v in videos for i in (v["youtube_id"], v["reupload_yt_id"])}
    lanes = {slug for q in queues for slug in q["slugs"]}
    slugs, lessons = {}, {}
    for v in videos:
        slugs.setdefault(clean(v["series"]), v["series_slug"])
        if v["ord"]:
            lessons.setdefault(v["series"], set()).add(v["ord"])
    names = [(set(re.findall(r"[^\W\d_]+", plain(n))) - _COMMON, found) for n, found in lessons.items()]
    out = []
    for v in site_only:
        if v["id"] in known:
            continue
        category = clean(v["category"])
        words = set(re.findall(r"[^\W\d_]+", plain(category))) - _COMMON
        numbers = set(_numbers(v["title"]))
        slug = slugs.get(category) or v.get("slug")
        same = any(words and n and (words <= n or n <= words) and numbers & found for n, found in names)
        # a row without its lesson number would jump the order of an archive lane
        ready = bool(category and slug and v.get("src_id")) and slug not in lanes
        out.append({**v, "category": category, "slug": slug, "same": same, "add": ready and not same})
    return sorted(out, key=lambda v: (v["category"], _numbers(v["title"]) or [0], v["id"]))


# --- New films ---------------------------------------------------------------
FILM_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")      # an id can begin with "-"
FILM_KINDS = {"series": "سلسلة", "hadith": "حديث"}


def ready_file(folder: Path, film: str, suffix: str) -> Path | None:
    """A finished film's own file: by id only, and never one that leads out of the folder."""
    if not FILM_ID.fullmatch(film):
        return None
    full = (folder / (film + suffix)).resolve()
    return full if full.parent == folder.resolve() and full.is_file() else None


def ready_films(folder: Path) -> list[dict]:
    """The finished films, newest first. What another program wrote there is not trusted: a bad json is skipped."""
    # ponytail: reads every json on each request; keep a list in memory if thousands make the page slow
    found = []
    for path in folder.glob("*.json"):
        film = path.stem
        try:
            info, video = ready_file(folder, film, ".json"), ready_file(folder, film, ".mp4")
            if not info or not video:
                continue
            picture = ready_file(folder, film, ".jpg")
            with info.open("rb") as f:
                data = json.loads(f.read(65536))
            title, source = clean(data["title"]), clean(data.get("source"))
            (title + source).encode()                    # half a character would break the page later
            at = datetime.fromisoformat(data["finished_at"].replace("Z", "+00:00"))
            at = (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).astimezone(CAIRO)
            if data["id"] != film or not title or not 0 < data["seconds"] < 86400:
                raise ValueError("fields")
            found.append({"id": film, "title": title, "kind": FILM_KINDS[data["kind"]], "source": source,
                          "seconds": round(data["seconds"]), "at": at,
                          # a film made again keeps its id: the time in the address drops the old copy
                          "video": f"/new-films/{film}/video?v={int(video.stat().st_mtime)}",
                          "picture": f"/new-films/{film}/picture?v={int(picture.stat().st_mtime) if picture else 0}"})
        except Exception as e:
            logger.warning("new films: %r skipped: %s", path.name, type(e).__name__)
    return sorted(found, key=lambda f: (f["at"], f["id"]), reverse=True)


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


def lessons_text(n: int) -> str:
    return counted(n, "درس", "درسان", "دروس", "درسًا")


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
