"""Move big, settled media-library videos to YouTube (unlisted) and off the disk.

One cron tick (`run`):
  1. confirm earlier uploads: once YouTube reports the video `processed`, write
     `<name>.youtube.json` next to the file and only then delete the file;
  2. scan the library for videos > min_size_mb and note when each size was first seen;
  3. upload the ones whose size has not changed for stable_hours, up to daily_cap a day.

State lives in `<root>/.offload/ledger.json`, keyed by "<inode>:<size>": a rename on the
/media page keeps the key (no second upload), a file that is still growing gets a new key
on every scan and so never looks stable.
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

log = logging.getLogger("media_offload")

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}
SKIP_DIRS = {".jobs", ".offload"}
SIDECAR = ".youtube.json"
DAY = 86400
MAX_ATTEMPTS = 3        # failed uploads of one file before it is left for a person


def sidecar_for(path: Path) -> Path:
    return path.with_name(path.name + SIDECAR)


def _has_sidecar(p: Path) -> bool:
    """Offloaded before (same name, any extension) - e.g. a copy pulled back by media_pull."""
    return sidecar_for(p).exists() or any(
        q.name[: -len(SIDECAR)].rsplit(".", 1)[0] == p.stem for q in p.parent.glob("*" + SIDECAR))


def _ledger_path(root: Path) -> Path:
    return root / ".offload" / "ledger.json"


def load_ledger(root: Path) -> dict:
    p = _ledger_path(root)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def save_ledger(root: Path, ledger: dict) -> None:
    p = _ledger_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(ledger, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)          # atomic: a crash never leaves a half ledger


def _videos(root: Path):
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in files:
            if Path(f).suffix.lower() in VIDEO_EXTS:
                yield Path(dirpath) / f


def _find_by_inode(root: Path, ino: int):
    return next((p for p in _videos(root) if p.stat().st_ino == ino), None)


def _status(youtube, video_id: str) -> dict:
    items = youtube.videos().list(part="status", id=video_id).execute().get("items") or []
    return items[0].get("status", {}) if items else {}


def _confirm(root: Path, youtube, ledger: dict, now: float) -> None:
    for key, e in ledger.items():
        if e.get("state") != "uploaded":
            continue
        try:
            st = _status(youtube, e["video_id"])
        except Exception as ex:
            log.warning("status check %s failed: %s", e["video_id"], ex)
            continue
        up = st.get("uploadStatus")
        if up in ("failed", "rejected", "deleted") or (not st and e["uploaded_at"] < now - DAY):
            e.update(state="failed", last_error=f"YouTube upload {up or 'missing'}: "
                     f"{st.get('failureReason') or st.get('rejectionReason') or ''}".strip())
            log.error("✗ %s: %s - file kept", e["rel"], e["last_error"])
            continue
        if up != "processed":
            continue            # still processing; next tick
        if st.get("privacyStatus") != "unlisted":
            e.update(state="failed", last_error=f"privacy is {st.get('privacyStatus')!r}, "
                     "expected 'unlisted' - not deleting")
            log.error("✗ %s: %s - file kept", e["rel"], e["last_error"])
            continue
        path = _find_by_inode(root, int(key.split(":")[0])) or root / e["rel"]
        side = {"video_id": e["video_id"], "url": f"https://youtu.be/{e['video_id']}",
                "original_size": e["size"], "original_name": path.name,
                "uploaded_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e["uploaded_at"])),
                "privacy": st.get("privacyStatus", "")}
        sidecar_for(path).write_text(json.dumps(side, ensure_ascii=False, indent=1), encoding="utf-8")
        if path.exists() and path.stat().st_size == e["size"]:
            path.unlink()
        e.update(state="done", rel=str(path.relative_to(root)))
        log.info("✓ offloaded %s -> %s (%.0f MB freed)", e["rel"], side["url"], e["size"] / 2 ** 20)
    save_ledger(root, ledger)


def run(root: Path, youtube, upload, *, min_size_mb: float = 200, stable_hours: float = 6,
        daily_cap: int = 3, now: float | None = None) -> dict:
    """One tick. `upload(path, title, description) -> video id` (unlisted). Returns counts."""
    now = time.time() if now is None else now
    root = Path(root)
    ledger = load_ledger(root)
    _confirm(root, youtube, ledger, now)

    seen = set()
    for p in _videos(root):
        st = p.stat()
        if st.st_size < min_size_mb * 2 ** 20 or _has_sidecar(p):
            continue
        key = f"{st.st_ino}:{st.st_size}"
        seen.add(key)
        ledger.setdefault(key, {"rel": str(p.relative_to(root)), "size": st.st_size,
                                "first_seen": now, "state": "watching", "attempts": 0})
        ledger[key]["rel"] = str(p.relative_to(root))
    for key in [k for k, e in ledger.items() if e["state"] == "watching" and k not in seen]:
        del ledger[key]         # grew, was removed or renamed away: start over

    # every attempt (ok or failed) spends upload quota, so every attempt counts
    used = sum(1 for e in ledger.values()
               if e.get("last_attempt") is not None and e["last_attempt"] > now - DAY)
    # a file that failed is tried again a day later, not on the next tick: each try costs upload quota
    ready = sorted((e["first_seen"], k) for k, e in ledger.items()
                   if e["state"] == "watching" and now - e["first_seen"] >= stable_hours * 3600
                   and (e.get("last_attempt") is None or e["last_attempt"] <= now - DAY))
    counts = {"uploaded": 0, "failed": 0, "watching": sum(e["state"] == "watching" for e in ledger.values())}
    for _, key in ready:
        if used >= daily_cap:
            log.info("daily cap %d reached, %d file(s) wait", daily_cap, len(ready) - counts["uploaded"] - counts["failed"])
            break
        e = ledger[key]
        path = root / e["rel"]
        used += 1
        # saved BEFORE the upload: if this process dies mid-upload the entry stays
        # 'uploading' and is never sent again automatically (check it by hand).
        e.update(state="uploading", last_attempt=now, attempts=e.get("attempts", 0) + 1)
        save_ledger(root, ledger)
        try:
            vid = upload(path, path.stem[:100], path.name)
        except Exception as ex:
            gave_up = e["attempts"] >= MAX_ATTEMPTS
            e.update(state="failed" if gave_up else "watching", last_error=str(ex)[:300])
            counts["failed"] += 1
            log.error("✗ upload %s failed (file kept%s): %s", e["rel"],
                      ", no more tries" if gave_up else "", e["last_error"])
            save_ledger(root, ledger)
            continue
        e.update(state="uploaded", video_id=vid, uploaded_at=now, last_error=None)
        save_ledger(root, ledger)           # recorded before anything else can fail
        counts["uploaded"] += 1
        log.info("↑ uploaded %s as unlisted https://youtu.be/%s (deleted once processed)", e["rel"], vid)
    save_ledger(root, ledger)
    return counts


def offloaded_items(root: Path) -> list:
    """Sidecars under the library, for the /media page."""
    items = []
    if not Path(root).is_dir():
        return items
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for f in sorted(files):
            if not f.endswith(SIDECAR):
                continue
            try:
                d = json.loads((Path(dirpath) / f).read_text(encoding="utf-8"))
            except Exception:
                continue
            folder = str(Path(dirpath).relative_to(root))
            items.append({
                "name": d.get("original_name") or f[: -len(SIDECAR)],
                "folder": "" if folder == "." else folder,
                "size_mb": round((d.get("original_size") or 0) / 2 ** 20, 1),
                "date": (d.get("uploaded_at") or "")[:10],
                "url": d.get("url") or f"https://youtu.be/{d.get('video_id', '')}",
                "video_id": d.get("video_id", ""),
                "sidecar": str(Path(dirpath) / f),
            })
    return items
