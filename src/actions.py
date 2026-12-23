"""What the dashboard's buttons change. One transaction each, written to dashboard_actions with its undo.

The item is looked up again inside the transaction, in the place the request names: a queue key
(catalog, lane:<slug>, motion, downloads) or series:<slug>. Workers read the result through src/controls.py.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from src import overview

LABELS = {"pause": "إيقاف", "resume": "تشغيل", "front": "النقل إلى المقدمة", "skip": "استبعاد", "retry": "إعادة النشر",
          "per-day": "عدد الأفلام في اليوم", "add": "إضافة"}
VIDEOS, FILMS, CONTROLS = "catalog_videos", "catalog_shorts", "queue_controls"
_KEY = {VIDEOS: "id", FILMS: "id", CONTROLS: "key"}
_STATUS = {VIDEOS: "process_status", FILMS: "status"}


class Refused(Exception):
    def __init__(self, status: int, text: str):
        super().__init__(text)
        self.status, self.text = status, text


def _gone() -> Refused:
    return Refused(404, "لم يعد في القائمة")


@contextmanager
def _write():
    con = sqlite3.connect(overview.DATA_DIR / "abuhafs.db", timeout=15, isolation_level=None)
    con.row_factory = sqlite3.Row
    try:
        try:
            con.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:      # a worker is writing: the dispatcher holds it while it reviews
            raise Refused(503, "النشر يعمل الآن، حاول بعد دقائق")
        _ensure(con)
        yield con
        con.execute("COMMIT")
    finally:
        if con.in_transaction:
            con.execute("ROLLBACK")
        con.close()


def _ensure(con: sqlite3.Connection) -> None:
    if "priority" not in {r[1] for r in con.execute("PRAGMA table_info(catalog_videos)")}:
        con.execute("ALTER TABLE catalog_videos ADD COLUMN priority INTEGER NOT NULL DEFAULT 0")
    con.execute("CREATE TABLE IF NOT EXISTS queue_controls (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    con.execute("CREATE TABLE IF NOT EXISTS dashboard_actions (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, "
                "user_id INTEGER, action TEXT, target TEXT, before_json TEXT, undone_at TEXT)")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --- Changing rows ----------------------------------------------------------
def _current(con, table: str, key, columns) -> dict | None:
    row = con.execute(f"SELECT {', '.join(columns)} FROM {table} WHERE {_KEY[table]}=?", (key,)).fetchone()
    return dict(row) if row else None


def _update(con, table: str, ids: list, **new) -> dict:
    """Set the columns and return what undo needs: the exact values before and after."""
    rows = [{"key": i, "before": _current(con, table, i, new), "after": new} for i in ids]
    sets = ", ".join(f"{c}=?" for c in new)
    con.executemany(f"UPDATE {table} SET {sets} WHERE id=?", [(*new.values(), i) for i in ids])
    return {"table": table, "rows": rows}


def _set_control(con, key: str, value: str) -> dict:
    new = {"value": value, "updated_at": _now()}
    before = _current(con, CONTROLS, key, new)
    con.execute("INSERT OR REPLACE INTO queue_controls (key, value, updated_at) VALUES (?,?,?)", (key, *new.values()))
    return {"table": CONTROLS, "rows": [{"key": key, "before": before, "after": new}]}


def _record(con, user_id: int, action: str, target: str, change: dict) -> int:
    return con.execute(
        "INSERT INTO dashboard_actions (at, user_id, action, target, before_json) VALUES (?,?,?,?,?)",
        (_now(), user_id, action, target, json.dumps(change, ensure_ascii=False))).lastrowid


# --- What can be done to what (the pages use these too) ----------------------
def movable(queues: list[dict], videos: list[dict], clips: list[dict]) -> set[int]:
    """Lessons that "to the front" really publishes next in their queue.

    An archive lane finishes its series in the order of its crontab line, so only lessons of its
    current series can move; a damaged file would hold the lane.
    """
    out = set()
    for q in queues:
        if q["kind"] in ("catalog", "downloads"):
            out |= {v["id"] for v in overview.queue_rows(q, videos, clips)}
        elif q["kind"] == "lane":
            rows = overview.queue_rows(q, videos, clips)
            out |= {v["id"] for v in rows if v["series_slug"] == rows[0]["series_slug"]
                    and v["download_status"] != "broken"}
    return out


def can_skip(v: dict) -> bool:
    return v["process_status"] in ("pending", "failed") and v["download_status"] != "downloading"


def series_front(rows: list[dict]) -> list[dict]:
    """The lessons a whole series moves with: those of the general catalog and its downloads."""
    return [v for v in rows if v["process_status"] == "pending"
            and v["download_status"] in ("downloaded", "pending", "failed")]


# --- Actions ----------------------------------------------------------------
class _State:
    """The database as it is inside the transaction."""

    def __init__(self, con):
        self.videos, self.clips = overview.rows(con)
        self.snap = overview.read_json("snapshot.json")
        self.queues = overview.parse_queues(self.snap.get("slots") or [], overview.user_controls(con))

    def queue(self, key: str) -> dict:
        q = next((q for q in self.queues if q["key"] == key), None)
        if not q:
            raise _gone()
        return q

    def lessons(self, place: str) -> list[dict]:
        if place.startswith("series:"):
            return [v for v in self.videos if v["series_slug"] == place[7:]]
        q = self.queue(place)
        return overview.queue_rows(q, self.videos, self.clips) if q["kind"] in ("catalog", "lane", "downloads") else []


def _film(con, action: str, item: int) -> tuple[str, dict] | None:
    films = overview.films(con)
    film = next((f for f in films if f["id"] == item), None)
    allowed = {"front": ("waiting",), "skip": ("waiting", "failed"), "retry": ("failed",)}[action]
    if not film or film["state"] not in allowed:
        raise _gone()
    if action == "front":
        if item == next(f["id"] for f in films if f["state"] == "waiting"):
            return None
        top = con.execute("SELECT MAX(priority) FROM catalog_shorts WHERE status='pending'").fetchone()[0]
        change = _update(con, FILMS, [item], priority=top + 1)
    else:
        change = _update(con, FILMS, [item], status="skipped" if action == "skip" else "pending")
    return overview.clean(film["title"]), change


def _lesson(con, state: _State, action: str, place: str, item: int | None) -> tuple[str, dict] | None:
    rows = state.lessons(place)
    if item is None:
        if not place.startswith("series:") or action == "retry":
            raise _gone()
        chosen = series_front(rows) if action == "front" else [
            v for v in rows if v["process_status"] == "pending" and can_skip(v)]
        name = f"{overview.clean(rows[0]['series'])} ({overview.lessons_text(len(chosen))})" if chosen else ""
    else:
        allowed = {"front": lambda v: v["id"] in movable(state.queues, state.videos, state.clips),
                   "skip": can_skip, "retry": lambda v: v["process_status"] == "failed"}[action]
        chosen = [v for v in rows if v["id"] == item and allowed(v)]
        name = overview.clean(chosen[0]["title"]) if chosen else ""
    if not chosen:
        raise _gone()
    ids = [v["id"] for v in chosen]
    if action == "front":
        if ":" not in place and item == rows[0]["id"]:
            return None
        top = max(v["priority"] for v in state.videos if v["process_status"] == "pending")
        return name, _update(con, VIDEOS, ids, priority=top + 1)
    if action == "skip":      # both columns: the download worker looks at download_status only
        return name, _update(con, VIDEOS, ids, process_status="skipped", download_status="skipped")
    return name, _update(con, VIDEOS, ids, process_status="pending")


def _add(con, state: _State, video: str, category: str) -> tuple[str, dict]:
    waiting = overview.site_rows(state.snap.get("site_only") or [], state.videos, state.queues)
    chosen = [v for v in waiting if v["add"] and (v["id"] == video if video else v["category"] == category)]
    if not chosen:
        raise _gone()
    names = {v["series_slug"]: v["series"] for v in state.videos}
    rows = []
    for v in chosen:
        new = {"src_id": int(v["src_id"]), "youtube_id": v["id"],
               "youtube_url": f"https://www.youtube.com/watch?v={v['id']}", "title": v["title"],
               "cat_id": int(v["cat_id"]) if v["cat_id"] else None, "series": names.get(v["slug"], v["category"]),
               "series_slug": v["slug"], "ord": int(v["ord"] or 0),
               "duration": int(v["duration"]) if v["duration"] else None, "thumb": v["thumb"] or None,
               "download_status": "pending", "process_status": "pending"}
        key = con.execute(f"INSERT INTO catalog_videos ({', '.join(new)}) VALUES ({', '.join('?' * len(new))})",
                          list(new.values())).lastrowid
        rows.append({"key": key, "before": None,
                     "after": {"download_status": "pending", "process_status": "pending", "priority": 0}})
    name = overview.clean(chosen[0]["title"]) if video else f"{category} ({overview.lessons_text(len(chosen))})"
    return name, {"table": VIDEOS, "rows": rows}


def do(user_id: int, action: str, place: str = "", item: str = "", value: str = "") -> int | None:
    """Run one button. Returns the action's id, or None when things already are as asked."""
    with _write() as con:
        state = _State(con)
        number = int(item) if item.isascii() and item.isdigit() else None
        if action in ("pause", "resume"):
            q = state.queue(place)
            if q["cron_off"]:
                raise _gone()
            if q["paused"] == (action == "pause"):
                return None
            done = q["name"], _set_control(con, f"paused:{place}", "1" if action == "pause" else "0")
        elif action == "per-day":
            if value not in ("1", "2", "3"):
                raise Refused(400, "اختر 1 أو 2 أو 3")
            if (overview.user_controls(con).get("motion_per_day") or "1") == value:
                return None
            done = value, _set_control(con, "motion_per_day", value)
        elif action in ("front", "skip", "retry"):
            if item and number is None:
                raise _gone()
            done = _film(con, action, number) if place == "motion" else _lesson(con, state, action, place, number)
        elif action == "add":
            done = _add(con, state, item, value)
        else:
            raise _gone()
        return _record(con, user_id, action, *done) if done else None


# --- Undo and the list ------------------------------------------------------
def _undo_rows(con, action: str, change: dict) -> list[dict]:
    """The rows to put back. Refused when one was changed after the action."""
    table, rows = change["table"], change["rows"]
    if action == "front":          # published or skipped since: its place no longer matters
        rows = [r for r in rows if _current(con, table, r["key"], (_STATUS[table],)) == {_STATUS[table]: "pending"}]
    if not rows or any(_current(con, table, r["key"], r["after"]) != r["after"] for r in rows):
        raise Refused(409, "تغيّر بعد الإجراء، ولا يمكن التراجع عنه")
    return rows


def undo(action_id: int) -> None:
    with _write() as con:
        done = con.execute("SELECT * FROM dashboard_actions WHERE id=?", (action_id,)).fetchone()
        if not done:
            raise _gone()
        if done["undone_at"]:
            raise Refused(409, "تم التراجع عنه من قبل")
        change = json.loads(done["before_json"])
        table = change["table"]
        for r in _undo_rows(con, done["action"], change):
            if r["before"] is None:
                con.execute(f"DELETE FROM {table} WHERE {_KEY[table]}=?", (r["key"],))
            else:
                sets = ", ".join(f"{c}=?" for c in r["before"])
                con.execute(f"UPDATE {table} SET {sets} WHERE {_KEY[table]}=?", (*r["before"].values(), r["key"]))
        con.execute("UPDATE dashboard_actions SET undone_at=? WHERE id=?", (_now(), action_id))


def last(con: sqlite3.Connection, limit: int = 100, only: int | None = None) -> list[dict]:
    """The latest actions with who did them; `undo` says whether it can still be taken back."""
    try:
        found = con.execute(
            "SELECT a.*, COALESCE(NULLIF(u.name,''), u.email, '') AS who FROM dashboard_actions a "
            f"LEFT JOIN users u ON u.id=a.user_id {'WHERE a.id=?' if only else ''} ORDER BY a.id DESC LIMIT ?",
            (only, limit) if only else (limit,)).fetchall()
    except sqlite3.OperationalError:      # no action was ever taken
        return []
    out = []
    for r in found:
        try:
            can = not r["undone_at"] and bool(_undo_rows(con, r["action"], json.loads(r["before_json"])))
        except Refused:
            can = False
        out.append({"id": r["id"], "at": datetime.fromisoformat(r["at"]), "who": r["who"], "undo": can,
                    "undone": bool(r["undone_at"]), "text": f"{LABELS.get(r['action'], '')}: {r['target']}"})
    return out
