"""Media offload: settled big videos go to YouTube (unlisted), then leave the disk.

YouTube is a fake; "size" thresholds are tiny so test files stay a few KB.
"""
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from src import media_offload as M

H = 3600
MB = 2 ** 20
KW = {"min_size_mb": 1 / 1024, "stable_hours": 6, "daily_cap": 3}   # 1 KB threshold


class FakeYT:
    def __init__(self):
        self.status = {}          # video id -> uploadStatus
        self.privacy = "unlisted"

    def videos(self):
        yt = self

        class _V:
            def list(self, part, id):
                s = yt.status.get(id)
                items = [{"status": {"uploadStatus": s, "privacyStatus": yt.privacy}}] if s else []
                return SimpleNamespace(execute=lambda: {"items": items})
        return _V()


class Uploader:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def __call__(self, path, title, description):
        self.calls.append(Path(path).name)
        if self.fail:
            raise RuntimeError("quotaExceeded")
        return f"VID{len(self.calls)}"


def big(root: Path, rel: str, size: int = 4096) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"\0" * size)
    return p


def test_happy_path_uploads_confirms_writes_sidecar_then_deletes(tmp_path):
    f = big(tmp_path, "دروس/المجلس 1.mp4")
    big(tmp_path, "small.mp4", 100)                    # under the size floor
    big(tmp_path, "talk.mp3", 8192)                    # audio: never offloaded
    yt, up = FakeYT(), Uploader()
    assert M.run(tmp_path, yt, up, now=0, **KW)["uploaded"] == 0       # just seen
    assert M.run(tmp_path, yt, up, now=7 * H, **KW)["uploaded"] == 1
    assert up.calls == ["المجلس 1.mp4"] and f.exists()

    M.run(tmp_path, yt, up, now=8 * H, **KW)          # not listed / processing yet
    yt.status["VID1"] = "uploaded"
    M.run(tmp_path, yt, up, now=9 * H, **KW)
    assert f.exists()                                  # only deleted once processed

    yt.status["VID1"] = "processed"
    M.run(tmp_path, yt, up, now=10 * H, **KW)
    assert not f.exists()
    side = json.loads((tmp_path / "دروس/المجلس 1.mp4.youtube.json").read_text(encoding="utf-8"))
    assert side["video_id"] == "VID1" and side["url"] == "https://youtu.be/VID1"
    assert side["original_size"] == 4096 and side["original_name"] == "المجلس 1.mp4"
    assert side["uploaded_at"]
    assert up.calls == ["المجلس 1.mp4"]                 # one upload in total
    items = M.offloaded_items(tmp_path)
    assert [(i["name"], i["folder"], i["video_id"]) for i in items] == [("المجلس 1.mp4", "دروس", "VID1")]


def test_growing_file_is_never_uploaded(tmp_path):
    f = big(tmp_path, "drive.mp4", 2048)
    up = Uploader()
    for hour in range(0, 30, 5):
        with open(f, "ab") as fh:
            fh.write(b"\0" * 1024)                     # upload/download still running
        M.run(tmp_path, FakeYT(), up, now=hour * H, **KW)
    assert up.calls == []
    M.run(tmp_path, FakeYT(), up, now=36 * H, **KW)    # settled 6 h after the last growth
    assert up.calls == ["drive.mp4"]


def test_daily_cap(tmp_path):
    for i in range(5):
        big(tmp_path, f"v{i}.mp4")
    up = Uploader()
    M.run(tmp_path, FakeYT(), up, now=0, **KW)
    assert M.run(tmp_path, FakeYT(), up, now=7 * H, **KW)["uploaded"] == 3
    assert M.run(tmp_path, FakeYT(), up, now=12 * H, **KW)["uploaded"] == 0
    assert M.run(tmp_path, FakeYT(), up, now=32 * H, **KW)["uploaded"] == 2
    assert sorted(up.calls) == [f"v{i}.mp4" for i in range(5)]


def test_failed_upload_keeps_file_and_logs(tmp_path, caplog):
    f = big(tmp_path, "a.mp4")
    up = Uploader(fail=True)
    M.run(tmp_path, FakeYT(), up, now=0, **KW)
    assert M.run(tmp_path, FakeYT(), up, now=7 * H, **KW)["failed"] == 1
    assert f.exists() and "quotaExceeded" in caplog.text
    e = next(iter(M.load_ledger(tmp_path).values()))
    assert e["state"] == "watching" and "quotaExceeded" in e["last_error"]
    M.run(tmp_path, FakeYT(), up, now=8 * H, **KW)
    assert len(up.calls) == 1                          # not again on the next tick
    up.fail = False
    M.run(tmp_path, FakeYT(), up, now=32 * H, **KW)
    assert len(up.calls) == 2                          # a day later it is


def test_three_failed_uploads_and_the_file_is_left_alone(tmp_path):
    f = big(tmp_path, "a.mp4")
    up = Uploader(fail=True)
    for day in range(6):
        M.run(tmp_path, FakeYT(), up, now=day * 25 * H, **KW)
    e = next(iter(M.load_ledger(tmp_path).values()))
    assert len(up.calls) == 3 and e["state"] == "failed" and f.exists()


def test_youtube_rejection_keeps_file(tmp_path):
    f = big(tmp_path, "a.mp4")
    yt, up = FakeYT(), Uploader()
    M.run(tmp_path, yt, up, now=0, **KW)
    M.run(tmp_path, yt, up, now=7 * H, **KW)
    yt.status["VID1"] = "rejected"
    M.run(tmp_path, yt, up, now=8 * H, **KW)
    assert f.exists() and not (tmp_path / "a.mp4.youtube.json").exists()
    M.run(tmp_path, yt, up, now=40 * H, **KW)
    assert up.calls == ["a.mp4"]                       # not re-uploaded automatically


def test_not_unlisted_is_never_deleted(tmp_path):
    f = big(tmp_path, "a.mp4")
    yt, up = FakeYT(), Uploader()
    M.run(tmp_path, yt, up, now=0, **KW)
    M.run(tmp_path, yt, up, now=7 * H, **KW)
    yt.status["VID1"] = "processed"
    yt.privacy = "private"
    M.run(tmp_path, yt, up, now=8 * H, **KW)
    assert f.exists() and not (tmp_path / "a.mp4.youtube.json").exists()
    assert "expected 'unlisted'" in next(iter(M.load_ledger(tmp_path).values()))["last_error"]


def test_crash_during_upload_is_not_retried(tmp_path):
    f = big(tmp_path, "a.mp4")
    up = Uploader()
    M.run(tmp_path, FakeYT(), up, now=0, **KW)

    def dies(path, title, description):
        raise SystemExit("killed")             # not an Exception: the process just ends
    with pytest.raises(SystemExit):
        M.run(tmp_path, FakeYT(), dies, now=7 * H, **KW)
    assert next(iter(M.load_ledger(tmp_path).values()))["state"] == "uploading"
    M.run(tmp_path, FakeYT(), up, now=40 * H, **KW)
    assert up.calls == [] and f.exists()


def test_never_offloads_twice(tmp_path):
    f = big(tmp_path, "a.mp4")
    yt, up = FakeYT(), Uploader()
    M.run(tmp_path, yt, up, now=0, **KW)
    M.run(tmp_path, yt, up, now=7 * H, **KW)
    yt.status["VID1"] = "uploaded"                    # YouTube still processing
    os.rename(f, tmp_path / "renamed.mp4")            # renamed on the /media page meanwhile
    M.run(tmp_path, yt, up, now=40 * H, **KW)
    assert up.calls == ["a.mp4"]
    yt.status["VID1"] = "processed"
    M.run(tmp_path, yt, up, now=41 * H, **KW)
    assert not (tmp_path / "renamed.mp4").exists()
    assert (tmp_path / "renamed.mp4.youtube.json").exists()
    # a copy pulled back later is not sent again
    big(tmp_path, "renamed.mp4")
    M.run(tmp_path, yt, up, now=50 * H, **KW)
    M.run(tmp_path, yt, up, now=80 * H, **KW)
    assert up.calls == ["a.mp4"]


def test_script_uploads_unlisted_and_respects_flag(tmp_path, monkeypatch, capsys):
    import media_offload as S
    big(tmp_path, "a.mp4")
    seen = {}
    cfg = SimpleNamespace(youtube={"default_category_id": "27"},
                          get=lambda *k, default=None: data.get(k[0], default))
    data = {"media_offload": {"enabled": False, "root": str(tmp_path), "min_size_mb": 0.001,
                              "stable_hours": 0}}
    monkeypatch.setattr(S, "Config", lambda p: cfg)
    import src.youtube_uploader as U
    monkeypatch.setattr(U, "get_youtube_service", lambda *a: FakeYT())
    monkeypatch.setattr(U, "upload_video", lambda yt, **k: seen.update(k) or "VIDX")
    monkeypatch.setattr("sys.argv", ["media_offload.py"])
    S.main()
    assert "disabled" in capsys.readouterr().out and not seen
    data["media_offload"]["enabled"] = True
    S.main()
    assert seen["privacy_status"] == "unlisted" and seen["video_path"] == tmp_path / "a.mp4"


def test_pull_back_by_name_and_id(tmp_path):
    import media_pull
    (tmp_path / "x").mkdir()
    (tmp_path / "x/المجلس.mkv.youtube.json").write_text(json.dumps(
        {"video_id": "VID9", "original_name": "المجلس.mkv", "original_size": 5}), encoding="utf-8")
    got = []

    def dl(vid, out, fmt):
        got.append(vid)
        Path(out).write_bytes(b"v" * 20000)
    out = media_pull.pull(tmp_path, "المجلس.mkv", download=dl)
    assert out == tmp_path / "x/المجلس.mp4" and got == ["VID9"]
    with pytest.raises(SystemExit):
        media_pull.pull(tmp_path, "VID9", download=dl)            # already there

    def broken(vid, out, fmt):
        Path(out).write_bytes(b"part")
        raise RuntimeError("403")
    with pytest.raises(RuntimeError):
        media_pull.pull(tmp_path, "VID9", to=tmp_path / "y", download=broken)
    assert list((tmp_path / "y").iterdir()) == []                # no partial left


def test_media_page_lists_offloaded_items(tmp_path, monkeypatch):
    import asyncio
    from starlette.requests import Request
    import src.dashboard_app as A
    big(tmp_path, "عادي.mp4")
    (tmp_path / "قديم.mp4.youtube.json").write_text(json.dumps(
        {"video_id": "VID7", "url": "https://youtu.be/VID7", "original_name": "قديم.mp4",
         "original_size": 300 * MB, "uploaded_at": "2026-12-01 10:00:00"}), encoding="utf-8")
    monkeypatch.setattr(A, "MEDIA_ROOT", tmp_path)
    req = Request({"type": "http", "method": "GET", "path": "/media", "headers": [],
                   "query_string": b"", "app": A.app, "router": A.app.router})
    resp = asyncio.run(A.media_page(req, SimpleNamespace(name="t", email="t")))
    html = resp.body.decode("utf-8")
    assert "عادي.mp4" in html and "▶ تشغيل" in html               # normal file unchanged
    assert "اتنقلت على يوتيوب" in html and "https://youtu.be/VID7" in html
    assert "300.0 MB" in html and "2026-12-01" in html
