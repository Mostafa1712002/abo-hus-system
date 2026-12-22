"""Hand-made clips (priority > 0) post before the automatic queue, in the order they were added."""
import sys

import pytest

import shorts_dispatcher as D
from conftest import FakeCfg


@pytest.fixture
def picked(db, tmp_path, monkeypatch):
    """Runs main() with the given flags; returns the ids it would post, best first."""
    for i, (pri, cut) in enumerate([(0, 0)] * 6 + [(0, 1), (1, 0), (1, 0), (2, 0)], 1):
        db.execute("INSERT INTO catalog_shorts (id, mp4_path, title, status, created_at, priority, cut_on_post) "
                   "VALUES (?,?,?,'pending',?,?,?)", (i, f"/x/{i}.mp4", str(i), f"2026-01-{i:02d}", pri, cut))
    db.commit()
    reviewed, got = [], []
    monkeypatch.setattr(D, "DB", tmp_path / "abuhafs.db")
    monkeypatch.setattr(D, "Config", lambda *_: FakeCfg(tmp_path))
    monkeypatch.setattr(D, "review_short", lambda r: reviewed.append(r["id"]) or {"verdict": "ready", "score": 9.9})
    monkeypatch.setattr(D, "get_youtube_service", lambda *_: None)
    monkeypatch.setattr(D, "run_queue", lambda c, y, con, rows, **k: got.extend(r["id"] for r in rows) or (0, 0, 0, 0))

    def run(*flags):
        got.clear()
        monkeypatch.setattr(sys, "argv", ["x", "--limit", "2", *flags])
        D.main()
        return list(got), reviewed
    return run


def test_priority_first_in_added_order(picked):
    ids, reviewed = picked()
    assert ids[:3] == [10, 8, 9]
    assert not {8, 9, 10} & set(reviewed)
    assert len(ids) > 3                       # the automatic queue still follows


def test_min_priority_leaves_automatic_cuts_out(picked):
    assert picked("--min-priority", "1")[0] == [10, 8, 9]
