"""لوحة تحكم الرفع التلقائي - FastAPI dashboard.

Routes only: numbers come from src/overview.py, what the buttons change is in src/actions.py.
Pages, deploy notes and limits: `docs/dashboard.md`.
"""
from __future__ import annotations

import json
import logging
import os
import secrets
from collections import deque
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import quote, urlsplit

from fastapi import Depends, FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from src import actions, overview
from src.config import Config
from src.db import User, get_session_factory, init_db
from src.pending_tracker import PendingTracker
from src.wave_planner import (
    find_videos_in_series,
    get_series_in_wave,
)

logger = logging.getLogger(__name__)

# --- Project paths ----------------------------------------------------------
PROJECT_ROOT = Path(__file__).resolve().parent.parent
PENDING_FILE = PROJECT_ROOT / "output" / "pending.json"
LOGS_DIR = PROJECT_ROOT / "logs"
PROCESS_LOG = LOGS_DIR / "process_check.log"
UPLOADER_LOG = LOGS_DIR / "uploader.log"
TEMPLATES_DIR = PROJECT_ROOT / "templates"
STATIC_DIR = PROJECT_ROOT / "static"
CONFIG_PATH = PROJECT_ROOT / "config.json"
SHORTS_DIR = Path(os.environ.get("ABUHAFS_SHORTS_DIR", str(PROJECT_ROOT.parent / "catalog_shorts")))
NEW_FILMS_DIR = Path(os.environ.get("ABUHAFS_NEW_FILMS_DIR", str(PROJECT_ROOT.parent / "films_ready")))

# Server-side logs (cron + systemd) live under /var/log on the production
# server. On Windows / dev machines this directory simply won't exist and
# we silently skip it.
SERVER_LOGS_DIR = Path("/var/log")
SERVER_LOG_GLOB = "abuhafs-*.log"

# Local logs the dashboard knows about. Order matters — the UI renders
# them top-to-bottom in this exact sequence so the most-watched files are
# above the fold.
LOCAL_LOG_NAMES = (
    "uploader.log",
    "cold_upload.log",
    "transcode.log",
    "sync_ops.log",
    "setup.log",
    "process_check.log",
)


# --- App --------------------------------------------------------------------
app = FastAPI(
    title="لوحة تحكم - قناة الشيخ سامي العربي",
    version="1.0.0",
    docs_url="/api/docs",
    redoc_url=None,
)

# Session middleware. Use ABUHAFS_SESSION_SECRET in prod; for dev we generate a
# fresh ephemeral secret per process and warn the operator that sessions will
# not survive a restart.
_SESSION_SECRET = os.environ.get("ABUHAFS_SESSION_SECRET")
if not _SESSION_SECRET:
    _SESSION_SECRET = secrets.token_urlsafe(32)
    logger.warning(
        "ABUHAFS_SESSION_SECRET not set — using an ephemeral random secret. "
        "Logins will be invalidated when the dashboard process restarts. "
        "Set this env var to a stable random string in systemd to fix."
    )
app.add_middleware(
    SessionMiddleware,
    secret_key=_SESSION_SECRET,
    session_cookie="abuhafs_session",
    max_age=14 * 24 * 60 * 60,  # 14 days
    same_site="lax",
    https_only=False,  # nginx in front handles TLS termination
)

# Initialize the DB lazily but eagerly enough that `current_user` doesn't have
# to do it on every request. Failures here are tolerated — the auth dependency
# will still kick users to /login.
try:
    _engine = init_db()
    _Session = get_session_factory(_engine)
except Exception as _e:  # pragma: no cover — defensive
    logger.error("DB init failed: %s — auth will fail open to /login", _e)
    _engine = None
    _Session = None

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


# --- Helpers ----------------------------------------------------------------
def _load_tracker() -> PendingTracker:
    """Always re-load from disk so the dashboard reflects pipeline writes."""
    return PendingTracker(PENDING_FILE)


def _load_config() -> Optional[Config]:
    try:
        return Config(str(CONFIG_PATH))
    except Exception as e:  # config might be missing in dev
        logger.warning("Config load failed: %s", e)
        return None


def _video_links(item_dict: dict) -> dict:
    """Build watch URLs for the video on each platform."""
    vid = item_dict.get("video_id") or ""
    meta = item_dict.get("metadata") or {}

    yt_url = f"https://www.youtube.com/watch?v={vid}" if vid else ""
    yt_short_urls = [
        f"https://www.youtube.com/shorts/{sid}"
        for sid in meta.get("short_video_ids", [])
        if sid
    ]

    fb_main = meta.get("fb_main_video_id")
    fb_url = f"https://www.facebook.com/watch/?v={fb_main}" if fb_main else ""
    fb_short_urls = [
        f"https://www.facebook.com/watch/?v={sid}"
        for sid in meta.get("fb_short_video_ids", [])
        if sid
    ]

    ig_short_urls = [
        f"https://www.instagram.com/reel/{mid}/"
        for mid in meta.get("ig_short_media_ids", [])
        if mid
    ]

    tg_main = meta.get("tg_main_message_id")
    tg_short = meta.get("tg_short_message_ids", []) or []
    tg_quote = meta.get("tg_quote_message_ids", []) or []

    return {
        "youtube": yt_url,
        "youtube_shorts": yt_short_urls,
        "facebook": fb_url,
        "facebook_shorts": fb_short_urls,
        "instagram_reels": ig_short_urls,
        "telegram_main_message_id": tg_main,
        "telegram_short_message_ids": tg_short,
        "telegram_quote_message_ids": tg_quote,
    }


def _is_today_utc(iso_ts: str) -> bool:
    if not iso_ts:
        return False
    try:
        dt = datetime.fromisoformat(iso_ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        today = datetime.now(timezone.utc).date()
        return dt.astimezone(timezone.utc).date() == today
    except Exception:
        return False


def _tail(path: Path, n: int) -> list[str]:
    """Return the last n lines of a text file. Safe on missing/locked files."""
    if not path.exists():
        return []
    try:
        # deque gives O(n) memory regardless of file size and is safe with
        # the file potentially being appended-to by another process.
        with path.open("r", encoding="utf-8", errors="replace") as f:
            return list(deque(f, maxlen=n))
    except Exception as e:
        logger.warning("tail %s failed: %s", path, e)
        return []


def _format_dict(item) -> dict:
    """asdict but tolerant of missing fields."""
    try:
        return asdict(item)
    except Exception:
        # Fall back to __dict__
        return dict(item.__dict__)


# --- Auth -------------------------------------------------------------------
class AuthRedirect(HTTPException):
    """Marker exception so the global handler can redirect HTML clients."""

    def __init__(self):
        super().__init__(status_code=401, detail="login required")


def _get_user_by_id(user_id: int) -> Optional[User]:
    if _Session is None:
        return None
    try:
        with _Session() as s:
            return s.get(User, user_id)
    except Exception as e:
        logger.warning("get_user_by_id failed: %s", e)
        return None


def current_user(request: Request) -> User:
    """Dependency: returns the logged-in User or raises AuthRedirect (401)."""
    uid = request.session.get("user_id")
    if not uid:
        raise AuthRedirect()
    user = _get_user_by_id(int(uid))
    if user is None:
        # Stale session.
        request.session.clear()
        raise AuthRedirect()
    return user


def _is_html_request(request: Request) -> bool:
    """Heuristic: is this a browser navigation (vs an HTMX/JSON XHR)?"""
    if request.headers.get("hx-request") == "true":
        return False
    accept = request.headers.get("accept", "")
    return "text/html" in accept


@app.exception_handler(AuthRedirect)
async def _auth_redirect_handler(request: Request, exc: AuthRedirect):
    if _is_html_request(request):
        next_url = "/"
        if request.method == "GET":
            next_url = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        return RedirectResponse(url=f"/login?next={quote(next_url, safe='/')}", status_code=303)
    # API/HTMX clients get a JSON 401 with an HX-Redirect hint so HTMX can act.
    return JSONResponse(
        {"detail": "login required"},
        status_code=401,
        headers={"HX-Redirect": "/login"},
    )


# --- Routes: Auth -----------------------------------------------------------
def _safe_path(path: str) -> str:
    """A path on this site, else the home page: never a redirect to another host."""
    return path if path.startswith("/") and not path.startswith("//") and "\\" not in path else "/"


def _login_page(request: Request, next: str, error: str = "", status_code: int = 200):
    return templates.TemplateResponse(
        request, "login.html", {"next": _safe_path(next), "error": error, "channel_name": CHANNEL_NAME},
        status_code=status_code)


@app.get("/login", response_class=HTMLResponse, include_in_schema=False)
async def login_form(request: Request, next: str = "/"):
    # If already logged in, bounce to dashboard.
    uid = request.session.get("user_id")
    if uid and _get_user_by_id(int(uid)) is not None:
        return RedirectResponse(url=_safe_path(next), status_code=303)
    return _login_page(request, next)


@app.post("/login", include_in_schema=False)
async def login_submit(
    request: Request,
    email: str = Form(""),
    password: str = Form(""),
    next: str = Form("/"),
):
    import bcrypt

    if _Session is None:
        return _login_page(request, next, "تعذّر الاتصال بقاعدة البيانات.", 500)

    email = (email or "").strip().lower()
    if not email or not password:
        return _login_page(request, next, "أدخل البريد وكلمة المرور.", 400)

    with _Session() as s:
        user = s.query(User).filter_by(email=email).first()
        if user is None:
            # Constant-ish work to avoid trivial timing oracle.
            bcrypt.checkpw(b"x", bcrypt.hashpw(b"x", bcrypt.gensalt()))
            return _login_page(request, next, "البريد أو كلمة المرور غير صحيحة.", 401)
        try:
            ok = bcrypt.checkpw(
                password.encode("utf-8"), user.password_hash.encode("utf-8")
            )
        except Exception as e:
            logger.warning("bcrypt check failed for %s: %s", email, e)
            ok = False
        if not ok:
            return _login_page(request, next, "البريد أو كلمة المرور غير صحيحة.", 401)
        user.last_login = datetime.utcnow()
        s.commit()
        request.session["user_id"] = user.id
        request.session["user_email"] = user.email
        request.session["user_name"] = user.name or user.email

    return RedirectResponse(url=_safe_path(next), status_code=303)


@app.get("/logout", include_in_schema=False)
async def logout(request: Request):
    request.session.clear()
    return RedirectResponse(url="/login", status_code=303)


# --- Routes: HTML -----------------------------------------------------------
CHANNEL_NAME = "قناة الشيخ سامي العربي"
FOLDER_NAMES = {
    "archive": "الأرشيف",
    "catalog_workspace": "الدروس الجاهزة",
    "catalog_shorts": "المقاطع القصيرة",
    "films_ready": "الأفلام الجديدة",
    "media_library": "المكتبة",
    "youtube-auto-uploader": "برنامج الرفع",
    "asr": "برنامج التفريغ",
    "catalog_meta": "بيانات الدروس",
}
SHORT_BUCKETS = {"published": "منشور", "ready": "جاهز", "archive": "الأرشيف", "source": "المصدر", "skipped": "مستبعد"}

templates.env.filters["clean"] = overview.clean
templates.env.filters["gb"] = overview.gb
templates.env.filters["num"] = "{:,}".format
templates.env.filters["minutes"] = lambda s: f"{s // 60}:{s % 60:02d}"


def _load_overview() -> dict:
    with overview.connect() as con:
        videos, clips = overview.rows(con)
        user, films = overview.user_controls(con), overview.films(con)
    snap = overview.read_json("snapshot.json")
    return {"videos": videos, "clips": clips, "films": films, "snap": snap, "now": datetime.now(timezone.utc),
            "queues": overview.parse_queues(snap.get("slots") or [], user), "user": user}


def _slot_rows(data: dict) -> list[dict]:
    now = data["now"]
    return [
        {**s, "date": s["at"].astimezone(overview.CAIRO).date(), "day": overview.day_name(s["at"], now),
         "clock": overview.clock(s["at"])}
        for s in overview.coming_slots(data["queues"], data["videos"], data["clips"], now)
    ]


def _page(request: Request, user: Optional[User], name: str, status_code: int = 200, **context):
    """Every page behind the login. After a button it also carries that action and its undo."""
    done = request.session.pop("done", None)
    if done:
        with overview.connect() as con:
            done = next(iter(actions.last(con, only=done)), None)
    return templates.TemplateResponse(
        request, name, status_code=status_code,
        context={"channel_name": CHANNEL_NAME, "buckets": overview.BUCKETS, "done": done,
                 "user_name": (user.name or user.email) if user else "", "admin": bool(user and user.is_admin),
                 "back": request.url.path + (f"?{request.url.query}" if request.url.query else ""), **context})


@app.exception_handler(StarletteHTTPException)
async def _error_page(request: Request, exc: StarletteHTTPException):
    if not _is_html_request(request) or request.url.path.startswith("/api/"):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)
    text = str(exc.detail)
    if text.isascii():           # FastAPI's own English messages
        text = "الصفحة غير موجودة" if exc.status_code == 404 else "تعذّر تنفيذ الطلب"
    return _page(request, None, "error.html", exc.status_code, text=text)


# --- Buttons ----------------------------------------------------------------
def controller(request: Request, user: User = Depends(current_user)) -> User:
    """An admin, from a form on this site."""
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="هذا الإجراء للمدير فقط")
    if urlsplit(request.headers.get("origin", "")).netloc != request.headers.get("host"):
        raise HTTPException(status_code=403, detail="تعذّر تنفيذ الطلب")
    return user


def _after(request: Request, back: str, action: Optional[int]) -> RedirectResponse:
    if action:
        request.session["done"] = action
    return RedirectResponse(url=_safe_path(back), status_code=303)


@app.post("/undo", include_in_schema=False)
def undo_action(request: Request, item: int = Form(...), back: str = Form("/"), user: User = Depends(controller)):
    try:
        actions.undo(item)
    except actions.Refused as e:
        raise HTTPException(status_code=e.status, detail=e.text)
    return _after(request, back, item)


@app.post("/do/{action}", include_in_schema=False)
def do_action(
    action: str, request: Request, place: str = Form(""), item: str = Form(""), value: str = Form(""),
    back: str = Form("/"), user: User = Depends(controller),
):
    try:
        done = actions.do(user.id, action, place, item, value)
    except actions.Refused as e:
        raise HTTPException(status_code=e.status, detail=e.text)
    return _after(request, back, done)


@app.get("/actions", response_class=HTMLResponse)
def actions_page(request: Request, user: User = Depends(current_user)):
    now = datetime.now(timezone.utc)
    with overview.connect() as con:
        found = actions.last(con)
    return _page(request, user, "actions.html", rows=[{**a, "at": overview.cairo_time(a["at"], now)} for a in found])


# --- Pages ------------------------------------------------------------------
def _film_cards(films: list[dict], data: dict) -> list[dict]:
    """What a film's card shows. Published films have no file here any more: YouTube has the picture."""
    snap = data["snap"]
    views, seconds = snap.get("views") or {}, snap.get("film_seconds") or {}
    order = {f["id"]: n for n, f in enumerate((f for f in data["films"] if f["state"] == "waiting"), 1)}
    cards = []
    for f in films:
        parent = f["parent_url"] or ""
        card = {**f, "seconds": seconds.get(str(f["id"])), "order": order.get(f["id"]),
                "lesson": f["lesson"] or f["series"], "lesson_url": parent if parent.startswith("https://") else "",
                "views": views.get(f["yt_short_id"]), "picture": f"/films/{f['id']}/picture",
                "video": f"/films/{f['id']}/video", "day": ""}
        if f["state"] == "published":
            card["video"] = f"https://www.youtube.com/shorts/{f['yt_short_id']}"
            card["picture"] = f"https://i.ytimg.com/vi/{f['yt_short_id']}/hqdefault.jpg"
            if f["posted_at"]:
                posted = datetime.fromisoformat(f["posted_at"]).replace(tzinfo=timezone.utc)
                card["day"] = overview.day_name(posted, data["now"])
        cards.append(card)
    return cards


@app.get("/", response_class=HTMLResponse)
def home(request: Request, user: User = Depends(current_user)):
    d = _load_overview()
    videos, snap, now, films = d["videos"], d["snap"], d["now"], d["films"]
    counts = overview.count_buckets(videos)
    remaining = counts["ready"] + counts["archive"] + counts["source"]
    per_day = snap.get("uploads_per_day") or {}
    left = overview.days_left(remaining, per_day, now)
    days = overview.last_days(per_day, now)
    folders = sorted((snap.get("folders") or {}).items(), key=lambda f: -f[1])
    pc = overview.read_json("pc.json")
    waiting = [f for f in films if f["state"] == "waiting"]
    published = _film_cards([f for f in films if f["state"] == "published"], d)
    views = [f["views"] for f in published if f["views"] is not None]
    made = snap.get("generated_at")
    return _page(
        request, user, "overview.html",
        updated=overview.cairo_time(datetime.fromisoformat(made), now) if made else "",
        alerts=overview.alerts(videos, d["clips"], d["queues"], snap, now, films),
        stopped=[q["name"] for q in d["queues"] if q["paused"] and not q["cron_off"]],
        counts=counts, total=len(videos), site_count=len(overview.site_rows(snap.get("site_only") or [], videos, d["queues"])),
        remaining=remaining, left=overview.days_text(left) if left else "",
        slots=_slot_rows(d)[:6],
        films=_film_cards(waiting[:6], d), films_waiting=len(waiting), films_published=len(published),
        films_views=sum(views) if views else None, latest=published[:4], top=max([*views, 1]),
        films_made=pc["films_made"] if isinstance(pc.get("films_made"), int) else None,
        days=[{**x, "label": f"{x['date'].day}/{x['date'].month}"} for x in days],
        peak=max([x["count"] for x in days] + [1]),
        disk=snap.get("disk"), low_disk=overview.LOW_DISK,
        folders=[(FOLDER_NAMES.get(n, n), size) for n, size in folders if size >= overview.GB / 10],
        films_gb=f"{pc['gb']:.1f} ج.ب" if isinstance(pc.get("gb"), (int, float)) else "",
    )


@app.get("/queue", response_class=HTMLResponse)
def queue_page(request: Request, user: User = Depends(current_user)):
    d = _load_overview()
    videos, now = d["videos"], d["now"]
    stuck = {v["id"]: v["reason"] or True for v in overview.stuck_downloads(videos, d["snap"])}
    movable = actions.movable(d["queues"], videos, d["clips"])
    queues = []
    for q in d["queues"]:
        rows = overview.queue_rows(q, videos, d["clips"])
        facts = []
        if q["kind"] == "downloads":
            last = overview.last_download(videos)
            if last:
                facts.append(f"آخر تحميل: {overview.cairo_time(last, now)}")
        elif rows and not q["paused"]:
            per_day = overview.slots_per_day(q, now)
            if per_day:
                facts = [f"يوميًّا: {per_day}", f"يكفي: {overview.days_text(-(-len(rows) // per_day))}"]
        items = [] if q["kind"] == "clips" else [
            {**r, "stuck": q["kind"] == "downloads" and stuck.get(r["id"]),
             "front": n > 0 and (q["kind"] == "motion" or r["id"] in movable)} for n, r in enumerate(rows[:25])]
        queues.append({**q, "count": len(rows), "facts": facts, "next": items})
    return _page(request, user, "queue.html", slots=_slot_rows(d), queues=queues,
                 films_a_day=d["user"].get("motion_per_day") or "1")


FILMS_A_PAGE = 24


@app.get("/films", response_class=HTMLResponse)
def films_page(request: Request, state: str = "waiting", q: str = "", page: int = Query(1, ge=1),
               user: User = Depends(current_user)):
    d = _load_overview()
    if state not in overview.FILM_STATES:
        state = "waiting"
    counts = {s: sum(f["state"] == s for f in d["films"]) for s in overview.FILM_STATES}
    words = overview.plain(q).split()
    found = [f for f in d["films"] if f["state"] == state
             and all(w in overview.plain(f"{f['title']} {f['lesson'] or ''} {f['series']}") for w in words)]
    pages = max(1, -(-len(found) // FILMS_A_PAGE))
    page = min(page, pages)
    return _page(
        request, user, "films.html", state=state, q=q, page=page, pages=pages, found=len(found),
        states=[(s, name, counts[s]) for s, name in overview.FILM_STATES.items() if counts[s] or s != "failed"],
        films=_film_cards(found[(page - 1) * FILMS_A_PAGE:page * FILMS_A_PAGE], d),
        films_a_day=d["user"].get("motion_per_day") or "1",
        queue=next((x for x in d["queues"] if x["key"] == "motion"), None))


def _film_file(film: int, column: str, kinds: dict) -> tuple[Path, str]:
    """A film's own file, by film id only, and only from inside the shorts folder."""
    with overview.connect() as con:
        row = con.execute(f"SELECT {column} FROM catalog_shorts WHERE id=? AND priority>=1", (film,)).fetchone()
    if row and row[0]:
        full = Path(row[0]).resolve()
        if full.is_relative_to(SHORTS_DIR.resolve()) and full.suffix.lower() in kinds and full.is_file():
            return full, kinds[full.suffix.lower()]
    raise HTTPException(status_code=404, detail="الملف غير موجود")


def _picture(full: Path, kind: str) -> FileResponse:
    return FileResponse(full, media_type=kind, headers={"Cache-Control": "private, max-age=86400",
                                                        "X-Content-Type-Options": "nosniff"})


@app.get("/films/{film}/video", include_in_schema=False)
def film_video(film: int, request: Request, user: User = Depends(current_user)):
    return _stream_file(request, *_film_file(film, "mp4_path", {".mp4": "video/mp4"}))


@app.get("/films/{film}/picture", include_in_schema=False)
def film_picture(film: int, user: User = Depends(current_user)):
    full, kind = _film_file(film, "thumb_path", {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"})
    return _picture(full, kind)


# Finished films that are in no queue: this page only shows them.
@app.get("/new-films", response_class=HTMLResponse)
def new_films_page(request: Request, page: int = Query(1, ge=1), user: User = Depends(current_user)):
    films, now = overview.ready_films(NEW_FILMS_DIR), datetime.now(timezone.utc)
    pages = max(1, -(-len(films) // FILMS_A_PAGE))
    page = min(page, pages)
    shown = films[(page - 1) * FILMS_A_PAGE:page * FILMS_A_PAGE]
    return _page(request, user, "new_films.html", total=len(films), page=page, pages=pages,
                 films=[{**f, "time": overview.cairo_time(f["at"], now)} for f in shown])


def _new_film_file(film: str, suffix: str) -> Path:
    full = overview.ready_file(NEW_FILMS_DIR, film, suffix)
    if not full:
        raise HTTPException(status_code=404, detail="الملف غير موجود")
    return full


@app.get("/new-films/{film}/video", include_in_schema=False)
def new_film_video(film: str, request: Request, user: User = Depends(current_user)):
    return _stream_file(request, _new_film_file(film, ".mp4"), "video/mp4")


@app.get("/new-films/{film}/picture", include_in_schema=False)
def new_film_picture(film: str, user: User = Depends(current_user)):
    return _picture(_new_film_file(film, ".jpg"), "image/jpeg")


@app.get("/inventory", response_class=HTMLResponse)
def inventory_page(request: Request, user: User = Depends(current_user)):
    d = _load_overview()
    videos = d["videos"]
    site = overview.site_rows(d["snap"].get("site_only") or [], videos, d["queues"])
    groups: dict = {}
    for v in site:
        groups.setdefault(v["category"], []).append(v)
    return _page(
        request, user, "inventory.html", counts=overview.count_buckets(videos), total=len(videos), short=SHORT_BUCKETS,
        series=overview.per_series(videos), site_count=len(site),
        site=sorted(({"name": n, "videos": vs, "add": sum(v["add"] for v in vs)} for n, vs in groups.items()),
                    key=lambda g: (not g["name"], -len(g["videos"]))),
    )


@app.get("/inventory/{slug}", response_class=HTMLResponse)
def inventory_series(slug: str, request: Request, user: User = Depends(current_user)):
    d = _load_overview()
    rows = [v for v in d["videos"] if v["series_slug"] == slug]
    if not rows:
        raise HTTPException(status_code=404, detail="series not found")
    stuck = {v["id"]: v for v in overview.stuck_downloads(rows, d["snap"])}
    movable = actions.movable(d["queues"], d["videos"], d["clips"])
    views = d["snap"].get("views") or {}
    lessons = []
    for v in sorted(rows, key=lambda v: (v["ord"], v["id"])):
        note, bad = "", True
        if v["process_status"] == "failed":
            note = "فشل النشر"
        elif v["id"] in stuck:
            note = ": ".join(filter(None, ("واقف في التحميل", stuck[v["id"]]["reason"])))
        elif v["process_status"] == "skipped":
            note, bad = overview.reason_text(v["download_error"]), False
        lessons.append({"id": v["id"], "title": v["title"], "bucket": overview.bucket(v), "note": note, "bad": bad,
                        "link": overview.video_link(v), "views": views.get(v["reupload_yt_id"]),
                        "front": v["id"] in movable, "skip": actions.can_skip(v),
                        "retry": v["process_status"] == "failed"})
    waiting = sum(v["process_status"] == "pending" and actions.can_skip(v) for v in rows)
    ahead = max(v["priority"] for v in d["videos"] if v["process_status"] == "pending") if waiting else 0
    can_front = actions.series_front(rows)
    return _page(request, user, "inventory_series.html", series=overview.per_series(rows)[0], lessons=lessons,
                 place=f"series:{slug}", can_front=bool(can_front),
                 at_front=bool(can_front and ahead and all(v["priority"] == ahead for v in can_front)),
                 waiting=overview.lessons_text(waiting) if waiting else "",
                 has_views=any(x["views"] is not None for x in lessons))


@app.get("/api/stats")
async def api_stats(user: User = Depends(current_user)):
    tracker = _load_tracker()
    items = tracker.all()

    counts = {
        "uploaded": 0,
        "captions_ready": 0,
        "processing": 0,
        "completed": 0,
        "failed": 0,
        "total": len(items),
    }
    today_completed = 0
    for it in items:
        counts[it.status] = counts.get(it.status, 0) + 1
        if it.status == "completed" and _is_today_utc(it.completed_at):
            today_completed += 1

    pending_total = (
        counts.get("uploaded", 0)
        + counts.get("captions_ready", 0)
        + counts.get("processing", 0)
    )

    return {
        "pending": counts.get("uploaded", 0) + counts.get("captions_ready", 0),
        "processing": counts.get("processing", 0),
        "completed": counts.get("completed", 0),
        "failed": counts.get("failed", 0),
        "today_completed": today_completed,
        "pending_total": pending_total,
        "total": counts["total"],
        "by_status": counts,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    }


@app.get("/api/videos")
async def api_videos(
    status: Optional[str] = Query(None),
    series: Optional[str] = Query(None),
    limit: int = Query(500, ge=1, le=5000),
    user: User = Depends(current_user),
):
    tracker = _load_tracker()
    items = [_format_dict(i) for i in tracker.all()]
    if status:
        items = [i for i in items if i.get("status") == status]
    if series:
        items = [i for i in items if (i.get("series") or "") == series]
    items.sort(key=lambda i: i.get("uploaded_at") or "", reverse=True)
    items = items[:limit]
    for i in items:
        i["links"] = _video_links(i)
    return {"count": len(items), "videos": items}


@app.get("/api/video/{video_id}")
async def api_video_one(video_id: str, user: User = Depends(current_user)):
    tracker = _load_tracker()
    item = tracker.get(video_id)
    if not item:
        raise HTTPException(status_code=404, detail=f"video_id {video_id} not found")
    d = _format_dict(item)
    d["links"] = _video_links(d)
    return d


@app.get("/api/logs")
async def api_logs(
    n: int = Query(200, ge=1, le=5000),
    user: User = Depends(current_user),
):
    return {
        "process_check": _tail(PROCESS_LOG, n),
        "uploader": _tail(UPLOADER_LOG, n),
        "n": n,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    }


def _resolve_log_path(name: str) -> Optional[Path]:
    """Resolve a log filename to a real path under either logs/ or /var/log.

    Hardened against directory-traversal: only the bare filename is taken
    (no slashes accepted), and the resolved path must live inside one of
    the two known log directories. ``None`` is returned for anything we
    don't recognize so the caller can return 404.
    """
    if not name or "/" in name or "\\" in name or name.startswith("."):
        return None
    # Local logs first.
    p = (LOGS_DIR / name).resolve()
    try:
        p.relative_to(LOGS_DIR.resolve())
        if p.exists():
            return p
    except ValueError:
        return None
    # Server logs — only allow the abuhafs-* pattern.
    if SERVER_LOGS_DIR.exists() and name.startswith("abuhafs-") and name.endswith(".log"):
        sp = (SERVER_LOGS_DIR / name).resolve()
        try:
            sp.relative_to(SERVER_LOGS_DIR.resolve())
            if sp.exists():
                return sp
        except ValueError:
            return None
    return None


def _list_log_files() -> list[dict]:
    """Return metadata for every log file the dashboard knows about.

    Each entry: ``{"name", "path", "size", "mtime", "exists"}``. The
    ordering is: local logs (in ``LOCAL_LOG_NAMES`` order) followed by any
    ``/var/log/abuhafs-*.log`` discovered on the server.
    """
    out: list[dict] = []
    seen: set[str] = set()

    for name in LOCAL_LOG_NAMES:
        p = LOGS_DIR / name
        seen.add(name)
        st = None
        if p.exists():
            try:
                st = p.stat()
            except OSError:
                st = None
        out.append({
            "name": name,
            "path": str(p),
            "size": st.st_size if st else 0,
            "mtime": (
                datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")
                if st else ""
            ),
            "exists": st is not None,
            "scope": "local",
        })

    # Pick up any extra local logs we don't know by name (so future log
    # files appear without code changes).
    if LOGS_DIR.exists():
        try:
            extras = sorted(p for p in LOGS_DIR.iterdir()
                            if p.is_file() and p.suffix == ".log"
                            and p.name not in seen)
        except OSError:
            extras = []
        for p in extras:
            try:
                st = p.stat()
            except OSError:
                continue
            out.append({
                "name": p.name,
                "path": str(p),
                "size": st.st_size,
                "mtime": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
                "exists": True,
                "scope": "local",
            })

    # Server-side logs (only on the production deployment).
    if SERVER_LOGS_DIR.exists():
        try:
            srv = sorted(SERVER_LOGS_DIR.glob(SERVER_LOG_GLOB))
        except OSError:
            srv = []
        for p in srv:
            try:
                st = p.stat()
            except OSError:
                continue
            out.append({
                "name": p.name,
                "path": str(p),
                "size": st.st_size,
                "mtime": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
                "exists": True,
                "scope": "server",
            })

    return out


@app.get("/api/logs/{name}")
async def api_log_one(
    name: str,
    n: int = Query(200, ge=1, le=10000),
    user: User = Depends(current_user),
):
    """Return the last `n` lines of the named log file.

    Accepts either a bare local log filename (``cold_upload.log``) or a
    server log filename (``abuhafs-process.log``). Returns 404 for unknown
    or path-traversing names.
    """
    p = _resolve_log_path(name)
    if p is None:
        raise HTTPException(status_code=404, detail=f"unknown log: {name}")
    try:
        st = p.stat()
        size = st.st_size
        mtime = datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")
    except OSError:
        size, mtime = 0, ""
    return {
        "name": name,
        "lines": _tail(p, n),
        "size": size,
        "mtime": mtime,
        "n": n,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    }


@app.get("/api/logs-list")
async def api_logs_list(user: User = Depends(current_user)):
    """List every log file the dashboard can show, with size + mtime."""
    return {
        "logs": _list_log_files(),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    }


@app.get("/api/library")
async def api_library(user: User = Depends(current_user)):
    cfg = _load_config()
    input_root_str = ""
    if cfg is not None:
        input_root_str = cfg.paths.get("videos_input", "")
    if not input_root_str:
        return {"error": "videos_input path is not configured", "waves": []}

    input_root = Path(input_root_str)
    tracker = _load_tracker()
    all_items = tracker.all()

    # Build lookup: original_path -> status
    path_to_status: dict[str, str] = {}
    for it in all_items:
        if it.original_path:
            path_to_status[it.original_path] = it.status

    waves_out = []
    for wave in (3, 2, 1):
        series_paths = []
        try:
            series_paths = get_series_in_wave(input_root, wave)
        except Exception as e:
            logger.warning("get_series_in_wave failed: %s", e)
            series_paths = []

        videos_total = 0
        videos_uploaded = 0  # any status (uploaded/processing/completed/failed)
        videos_completed = 0
        videos_failed = 0
        series_breakdown = []

        for sp in series_paths:
            try:
                videos = find_videos_in_series(sp)
            except Exception:
                videos = []

            s_total = len(videos)
            s_uploaded = 0
            s_completed = 0
            s_failed = 0
            for v in videos:
                st = path_to_status.get(str(v))
                if st is None:
                    continue
                s_uploaded += 1
                if st == "completed":
                    s_completed += 1
                elif st == "failed":
                    s_failed += 1

            videos_total += s_total
            videos_uploaded += s_uploaded
            videos_completed += s_completed
            videos_failed += s_failed

            series_breakdown.append({
                "name": sp.name,
                "videos_total": s_total,
                "videos_uploaded": s_uploaded,
                "videos_completed": s_completed,
                "videos_remaining": max(0, s_total - s_uploaded),
            })

        videos_remaining = max(0, videos_total - videos_uploaded)
        progress_pct = (
            round(100.0 * videos_uploaded / videos_total, 1)
            if videos_total else 0.0
        )

        waves_out.append({
            "wave": wave,
            "series_count": len(series_paths),
            "videos_total": videos_total,
            "videos_uploaded": videos_uploaded,
            "videos_completed": videos_completed,
            "videos_failed": videos_failed,
            "videos_remaining": videos_remaining,
            "progress_pct": progress_pct,
            "series": series_breakdown,
        })

    return {
        "input_root": str(input_root),
        "waves": waves_out,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    }


@app.get("/api/recent")
async def api_recent(
    limit: int = Query(20, ge=1, le=200),
    user: User = Depends(current_user),
):
    tracker = _load_tracker()
    items = [
        _format_dict(i) for i in tracker.all()
        if i.status in ("completed", "failed")
    ]
    items.sort(
        key=lambda i: i.get("completed_at") or i.get("uploaded_at") or "",
        reverse=True,
    )
    items = items[:limit]
    for i in items:
        i["links"] = _video_links(i)
    return {"count": len(items), "videos": items}


@app.post("/api/retry/{video_id}")
async def api_retry(video_id: str, user: User = Depends(current_user)):
    tracker = _load_tracker()
    item = tracker.get(video_id)
    if not item:
        raise HTTPException(status_code=404, detail=f"video_id {video_id} not found")
    if item.status != "failed":
        raise HTTPException(
            status_code=400,
            detail=f"only failed videos can be retried, current status={item.status}",
        )
    tracker.update(
        video_id,
        status="uploaded",
        error="",
        captions_checked_count=0,
    )
    return {"ok": True, "video_id": video_id, "status": "uploaded"}


# Convenience: also expose pending.json raw for debugging
@app.get("/api/pending.json", include_in_schema=False)
async def api_pending_raw(user: User = Depends(current_user)):
    if not PENDING_FILE.exists():
        return JSONResponse([])
    try:
        return JSONResponse(json.loads(PENDING_FILE.read_text(encoding="utf-8")))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# --- Logs Hub ---------------------------------------------------------------
def _human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def _log_tail(name: str, n: int) -> dict:
    """The last lines of one log for its page: errors and successes are marked."""
    p = _resolve_log_path(name)
    if p is None:
        raise HTTPException(status_code=404, detail="الملف غير موجود")
    lines = []
    for line in _tail(p, n):
        low, mark = line.lower(), ""
        if any(w in low for w in ("error", "failed", "traceback")):
            mark = "err"
        elif any(w in low for w in ("completed", " ok ", "success", "uploaded", "=== done")):
            mark = "ok"
        lines.append((mark, line.rstrip("\n")))
    return {"lines": lines}


@app.get("/logs", response_class=HTMLResponse)
def logs_hub(request: Request, file: str = "", n: int = Query(120, ge=1, le=5000),
             user: User = Depends(current_user)):
    now = datetime.now(timezone.utc)
    logs = []
    for item in _list_log_files():
        if item["exists"]:
            at = datetime.fromisoformat(item["mtime"]).astimezone(timezone.utc)
            logs.append({"name": item["name"], "at": at, "size": _human_size(item["size"]),
                         "time": overview.cairo_time(at, now)})
    logs.sort(key=lambda x: x["at"], reverse=True)
    file = file or (logs[0]["name"] if logs else "")
    return _page(request, user, "logs.html", logs=logs, file=file, **(_log_tail(file, n) if file else {"lines": []}))


@app.get("/partials/log/{name}", response_class=HTMLResponse, include_in_schema=False)
def partial_log_one(request: Request, name: str, n: int = Query(120, ge=1, le=5000),
                    user: User = Depends(current_user)):
    """The lines alone: the page refreshes them every 10 seconds."""
    return templates.TemplateResponse(request, "_log.html", _log_tail(name, n))


# --- Old addresses -----------------------------------------------------------
@app.get("/catalog", include_in_schema=False)
@app.get("/series", include_in_schema=False)
@app.get("/series/{name:path}", include_in_schema=False)
@app.get("/video/{video_id}", include_in_schema=False)
def old_pages(user: User = Depends(current_user)):
    return RedirectResponse(url="/inventory", status_code=303)


# ===========================================================================
# Catalog (abuhafs.info re-upload) — download tracking
# Appended by the channel re-upload initiative. Queries the catalog_videos
# table (created by import_catalog.py) directly via the existing engine.
# ===========================================================================
from sqlalchemy import text as _sql_text  # noqa: E402


def _catalog_series_rows():
    """Per-series download/process aggregates from catalog_videos."""
    if _engine is None:
        return []
    sql = _sql_text(
        """
        SELECT series, series_slug,
               COUNT(*) AS total,
               SUM(download_status='downloaded') AS downloaded,
               SUM(download_status='downloading') AS downloading,
               SUM(download_status='failed') AS failed,
               SUM(download_status='skipped') AS skipped,
               SUM(download_status='pending') AS pending,
               SUM(process_status='done') AS processed,
               COALESCE(SUM(download_bytes),0) AS bytes
        FROM catalog_videos
        GROUP BY series_slug
        ORDER BY total DESC
        """
    )
    out = []
    with _engine.connect() as conn:
        for r in conn.execute(sql).mappings():
            d = dict(r)
            d["gb"] = round((d.get("bytes") or 0) / (1024 ** 3), 2)
            done = (d.get("downloaded") or 0) + (d.get("skipped") or 0)
            d["pct"] = round(100 * done / d["total"], 1) if d["total"] else 0
            out.append(d)
    return out


def _catalog_totals():
    if _engine is None:
        return {}
    sql = _sql_text(
        """SELECT download_status AS st, COUNT(*) AS n,
                  COALESCE(SUM(download_bytes),0) AS bytes
           FROM catalog_videos GROUP BY download_status"""
    )
    totals = {"pending": 0, "downloading": 0, "downloaded": 0, "failed": 0, "skipped": 0, "gb": 0.0, "total": 0}
    with _engine.connect() as conn:
        for r in conn.execute(sql).mappings():
            totals[r["st"]] = r["n"]
            totals["total"] += r["n"]
            totals["gb"] += (r["bytes"] or 0) / (1024 ** 3)
    totals["gb"] = round(totals["gb"], 2)
    return totals


@app.get("/api/catalog")
async def api_catalog(user: User = Depends(current_user)):
    return JSONResponse({"totals": _catalog_totals(), "series": _catalog_series_rows()})


# === MEDIA-LIBRARY-BLOCK START (managed: replace whole region, do not split) ===
# Media Library — upload / drive-fetch / rename / in-browser player.
# Storage is /opt/abuhafs/media_library (OUTSIDE the pipeline's catalog_workspace).
# Hardened: media-extension allowlist + hardcoded MIME + nosniff (no inline XSS).
import re as _media_re
import json as _media_json
import secrets as _media_secrets
import subprocess as _media_subprocess
import mimetypes as _media_mimetypes  # kept for reference; NOT trusted for serving
from fastapi import File as _MediaFile, UploadFile as _MediaUploadFile
from fastapi.responses import StreamingResponse as _MediaStreamingResponse

MEDIA_ROOT = Path(os.environ.get("ABUHAFS_MEDIA_ROOT", str(PROJECT_ROOT.parent / "media_library")))
_MEDIA_JOBS_DIR = MEDIA_ROOT / ".jobs"
_MEDIA_AUDIO_EXTS = {".mp3", ".m4a", ".wav", ".aac", ".ogg", ".opus", ".flac"}
_MEDIA_VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}
_MEDIA_EXTS = _MEDIA_AUDIO_EXTS | _MEDIA_VIDEO_EXTS
# Hardcoded MIME map — we NEVER trust mimetypes.guess_type for serving, to avoid
# serving an attacker-controlled file as text/html and getting stored XSS.
_MEDIA_MIME = {
    ".mp4": "video/mp4", ".mov": "video/quicktime", ".mkv": "video/x-matroska",
    ".webm": "video/webm", ".m4v": "video/x-m4v", ".avi": "video/x-msvideo",
    ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".wav": "audio/wav",
    ".aac": "audio/aac", ".ogg": "audio/ogg", ".opus": "audio/ogg",
    ".flac": "audio/flac",
}


def _media_safe_name(name: str, fallback_ext: str = "") -> str:
    """Sanitize a user-supplied file name: no path separators, no traversal."""
    name = (name or "").strip().replace("/", " ").replace("\\", " ").strip()
    name = name.lstrip(".").strip()
    if not name:
        name = "ملف"
    if not Path(name).suffix and fallback_ext:
        name = name + fallback_ext
    return name


def _media_is_allowed(name: str) -> bool:
    return Path(name).suffix.lower() in _MEDIA_EXTS


def _media_resolve(rel):
    """Resolve a relative path under MEDIA_ROOT, blocking traversal escapes."""
    if rel is None:
        return None
    rel = rel.strip().lstrip("/")
    base = MEDIA_ROOT.resolve()
    cand = (base / rel).resolve()
    try:
        cand.relative_to(base)
    except ValueError:
        return None
    return cand


def _media_target_dir(folder: str):
    folder = (folder or "").strip().strip("/")
    if not folder:
        return MEDIA_ROOT
    segs = [s for s in _media_re.split(r"[\\/]+", folder) if s and s not in (".", "..")]
    return _media_resolve("/".join(segs)) if segs else MEDIA_ROOT


def _media_items() -> list:
    base = MEDIA_ROOT
    base.mkdir(parents=True, exist_ok=True)
    items = []
    for root, dirs, files in os.walk(base):
        dirs[:] = [d for d in sorted(dirs) if d != ".jobs"]
        for f in sorted(files):
            ext = Path(f).suffix.lower()
            if ext not in _MEDIA_EXTS:
                continue
            full = Path(root) / f
            rel = str(full.relative_to(base))
            try:
                size = full.stat().st_size
            except OSError:
                size = 0
            folder = str(Path(root).relative_to(base))
            items.append({
                "rel": rel,
                "name": f,
                "folder": "" if folder == "." else folder,
                "size_mb": round(size / (1024 * 1024), 1),
                "is_audio": ext in _MEDIA_AUDIO_EXTS,
            })
    return items


def _media_offloaded_items(root):
    try:
        from src.media_offload import offloaded_items  # big files moved to YouTube (unlisted)
        return offloaded_items(root)
    except Exception as e:  # never break the page over a bad sidecar
        logger.warning("media offloaded list failed: %s", e)
        return []


def _media_extract_drive_id(url: str):
    url = (url or "").strip()
    m = _media_re.search(r"/d/([A-Za-z0-9_-]{20,})", url) or _media_re.search(
        r"[?&]id=([A-Za-z0-9_-]{20,})", url
    )
    if m:
        return m.group(1)
    if _media_re.fullmatch(r"[A-Za-z0-9_-]{20,}", url):
        return url
    return None


@app.get("/media", response_class=HTMLResponse)
def media_page(request: Request, user: User = Depends(current_user)):
    return _page(request, user, "media.html", items=_media_items(), offloaded=_media_offloaded_items(MEDIA_ROOT))


@app.post("/media/upload", include_in_schema=False)
async def media_upload(
    request: Request,
    file: _MediaUploadFile = _MediaFile(...),
    folder: str = Form(""),
    name: str = Form(""),
    user: User = Depends(current_user),
):
    dest_dir = _media_target_dir(folder)
    if dest_dir is None:
        raise HTTPException(status_code=400, detail="bad folder")
    fallback_ext = Path(file.filename or "").suffix
    fname = _media_safe_name(name or (file.filename or "upload"), fallback_ext)
    if not _media_is_allowed(fname):
        raise HTTPException(status_code=400, detail="نوع ملف غير مسموح — فيديو/صوت فقط")
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / fname
    stem, suf = dest.stem, dest.suffix
    i = 1
    while dest.exists():
        dest = dest_dir / f"{stem} ({i}){suf}"
        i += 1
    with open(dest, "wb") as out:
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            out.write(chunk)
    await file.close()
    try:
        logger.info("media upload: %s (%d bytes)", dest, dest.stat().st_size)
    except OSError:
        pass
    return RedirectResponse("/media", status_code=303)


@app.post("/media/drive", include_in_schema=False)
async def media_drive(
    request: Request,
    url: str = Form(...),
    folder: str = Form(""),
    name: str = Form(""),
    user: User = Depends(current_user),
):
    fid = _media_extract_drive_id(url)
    if not fid:
        raise HTTPException(status_code=400, detail="رابط Google Drive غير صالح")
    target_dir = _media_target_dir(folder)
    if target_dir is None:
        raise HTTPException(status_code=400, detail="bad folder")
    target_dir.mkdir(parents=True, exist_ok=True)

    job = {
        "id": _media_secrets.token_hex(6),
        "file_id": fid,
        "url": url.strip(),
        "folder": (folder or "").strip().strip("/"),
        "status": "queued",
        "started": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    if name and name.strip():
        fname = _media_safe_name(name, ".mp4")
        if not _media_is_allowed(fname):
            raise HTTPException(status_code=400, detail="نوع ملف غير مسموح — فيديو/صوت فقط")
        job["dest"] = str(target_dir / fname)
        job["name"] = fname
    else:
        job["dir"] = str(target_dir)
        job["name"] = "(اسم الملف الأصلي)"

    _MEDIA_JOBS_DIR.mkdir(parents=True, exist_ok=True)
    jf = _MEDIA_JOBS_DIR / (job["id"] + ".json")
    jf.write_text(_media_json.dumps(job, ensure_ascii=False), encoding="utf-8")

    helper = str(PROJECT_ROOT / "scripts" / "drive_fetch.py")
    venv_py = str(PROJECT_ROOT / "venv" / "bin" / "python")
    _media_subprocess.Popen(
        [venv_py, helper, str(jf)],
        start_new_session=True,
        stdout=_media_subprocess.DEVNULL,
        stderr=_media_subprocess.DEVNULL,
    )
    logger.info("media drive job %s queued: %s", job["id"], fid)
    return RedirectResponse("/media", status_code=303)


@app.get("/media/jobs", include_in_schema=False)
async def media_jobs(user: User = Depends(current_user)):
    jobs = []
    if _MEDIA_JOBS_DIR.is_dir():
        for jf in _MEDIA_JOBS_DIR.glob("*.json"):
            try:
                jobs.append(_media_json.loads(jf.read_text(encoding="utf-8")))
            except Exception:
                pass
    jobs.sort(key=lambda j: j.get("started", ""), reverse=True)
    return JSONResponse({"jobs": jobs[:20]})


@app.post("/media/rename", include_in_schema=False)
async def media_rename(
    old: str = Form(...),
    new: str = Form(...),
    user: User = Depends(current_user),
):
    src = _media_resolve(old)
    if not src or not src.is_file():
        raise HTTPException(status_code=404, detail="not found")
    new_name = _media_safe_name(new, src.suffix)
    if not _media_is_allowed(new_name):
        raise HTTPException(status_code=400, detail="امتداد غير مسموح")
    dst = src.parent / new_name
    if dst.exists() and dst != src:
        raise HTTPException(status_code=409, detail="name exists")
    src.rename(dst)
    logger.info("media rename: %s -> %s", src, dst)
    return RedirectResponse("/media", status_code=303)


@app.get("/media/stream/{rel_path:path}", include_in_schema=False)
async def media_stream(rel_path: str, request: Request, user: User = Depends(current_user)):
    full = _media_resolve(rel_path)
    if not full or not full.is_file():
        raise HTTPException(status_code=404, detail="not found")
    ext = full.suffix.lower()
    if ext not in _MEDIA_EXTS:  # never serve non-media inline
        raise HTTPException(status_code=404, detail="not found")
    return _stream_file(request, full, _MEDIA_MIME.get(ext, "application/octet-stream"))  # hardcoded, never sniffed


def _stream_file(request: Request, full: Path, ctype: str):
    """A media file in chunks, with Range so a player can seek. The caller has checked the path."""
    file_size = full.stat().st_size
    range_header = request.headers.get("range")
    chunk_size = 1024 * 1024
    base_headers = {"Accept-Ranges": "bytes", "X-Content-Type-Options": "nosniff"}

    if range_header:
        m = _media_re.match(r"bytes=(\d+)-(\d*)", range_header)
        if not m:
            raise HTTPException(status_code=416, detail="bad range")
        start = int(m.group(1))
        end = int(m.group(2)) if m.group(2) else file_size - 1
        end = min(end, file_size - 1)
        if start > end:
            raise HTTPException(status_code=416, detail="bad range")
        length = end - start + 1

        def gen_range():
            with open(full, "rb") as f:
                f.seek(start)
                remaining = length
                while remaining > 0:
                    data = f.read(min(chunk_size, remaining))
                    if not data:
                        break
                    remaining -= len(data)
                    yield data

        headers = dict(base_headers)
        headers.update({
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Content-Length": str(length),
        })
        return _MediaStreamingResponse(
            gen_range(), status_code=206, headers=headers, media_type=ctype
        )

    def gen_all():
        with open(full, "rb") as f:
            while True:
                data = f.read(chunk_size)
                if not data:
                    break
                yield data

    headers = dict(base_headers)
    headers["Content-Length"] = str(file_size)
    return _MediaStreamingResponse(gen_all(), media_type=ctype, headers=headers)
# === MEDIA-LIBRARY-BLOCK END ===
