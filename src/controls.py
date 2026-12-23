"""Queue controls set on the dashboard and read by the workers. sqlite only, no web imports.

The live channel must never stop because of the dashboard: a missing table, a missing column
or a database error always means "as if nothing was set".

`python -m src.controls downloads` prints 1 when that queue is paused (for shell scripts).
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

DB = Path(__file__).resolve().parent.parent / "data" / "abuhafs.db"


def value(con: sqlite3.Connection, key: str) -> str | None:
    try:
        row = con.execute("SELECT value FROM queue_controls WHERE key=?", (key,)).fetchone()
    except sqlite3.Error:
        return None
    return row[0] if row else None


def paused(con: sqlite3.Connection, queue: str) -> bool:
    """queue: catalog, lane:<first slug>, motion, clips or downloads."""
    return value(con, f"paused:{queue}") == "1"


def per_day(con: sqlite3.Connection) -> int:
    """Motion films a day."""
    return film_count(value(con, "motion_per_day"))


def film_count(text: str | None) -> int:
    return int(text) if text in ("1", "2", "3") else 1


def by_priority(con: sqlite3.Connection) -> str:
    """Start of an ORDER BY over catalog_videos: empty until the column exists."""
    try:
        columns = {r[1] for r in con.execute("PRAGMA table_info(catalog_videos)")}
    except sqlite3.Error:
        return ""
    return "priority DESC, " if "priority" in columns else ""


if __name__ == "__main__":
    print(int(paused(sqlite3.connect(DB), sys.argv[1])))
