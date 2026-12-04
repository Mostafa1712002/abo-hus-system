# Design: Media offload

## Pieces
- `src/media_offload.py` — scan, ledger, upload, confirm, `offloaded_items()` for the page.
- `scripts/media_offload.py` — cron entry (hourly), builds the YouTube service and calls `run()`.
- `scripts/media_pull.py` — pull one back with `catalog_download_worker.loader_download`.
- Dashboard `/media` — extra "on YouTube" list from the sidecars.

## Ledger
`<root>/.offload/ledger.json`, written atomically (tmp + `os.replace`). Key `"<inode>:<size>"`
so a rename on the page does not cause a second upload and a growing file gets a new key.
```
{"<ino>:<size>": {"rel", "size", "first_seen", "state": watching|uploaded|done|failed,
                 "video_id", "uploaded_at", "attempts", "last_error", "last_attempt"}}
```

## Run (one cron tick)
1. Confirm: every `uploaded` entry -> `videos.list(part=status)`; `processed` -> sidecar, delete,
   `done`; `failed`/`rejected` -> `failed`, keep file; otherwise wait for the next tick.
2. Scan: video files > min size, not having a sidecar. New key -> `watching` with `first_seen`.
   Watching keys not seen any more (file grew/removed) are dropped.
3. Upload: watching entries older than `stable_hours`, oldest first, while uploads+attempts in the
   last 24 h < `daily_cap`. Success -> `uploaded` saved immediately. Exception -> stays watching,
   `last_error`, attempt counted.

Sidecar is written before the delete; delete only after the API says processed and unlisted
privacy was requested. Title = file stem (100 chars), description = original file name.

## Review follow-ups
- The script takes a non-blocking lock (`.offload/run.lock`); cron also wraps it in `flock -n`.
- The entry is saved as `uploading` before `upload_video` starts; a process killed mid-upload
  leaves it there and it is never sent again automatically (check it by hand with --dry-run).
- Delete only when YouTube says `processed` AND privacy `unlisted`; anything else -> failed, file kept.
