# Requirements: Media offload

## Overview
Big videos in the media library (`/opt/abuhafs/media_library`) sit on disk for months.
A cron script moves big, settled videos to the channel as unlisted and deletes the local copy.

## User stories

### US-001: Offload big settled videos
- WHILE `media_offload.enabled` is false THE SYSTEM SHALL do nothing.
- WHEN a video file is larger than `media_offload.min_size_mb` (default 200) AND its size has not changed for `media_offload.stable_hours` (default 6) THE SYSTEM SHALL upload it as UNLISTED with the existing `upload_video`.
- WHEN the upload returns an id THE SYSTEM SHALL record it in the ledger at once.
- WHEN the API reports the video `processed` THE SYSTEM SHALL write `<name>.youtube.json` (video id, url, original size, upload time, original name) next to the file and only then delete the file.
- WHEN the API reports the upload failed or rejected THE SYSTEM SHALL keep the file and log why.

### US-002: Limits and safety
- THE SYSTEM SHALL upload at most `media_offload.daily_cap` (default 3) files per 24 h, counting failed attempts.
- WHEN an upload fails THE SYSTEM SHALL keep the file, log the error and retry on a later run.
- THE SYSTEM SHALL never upload the same file twice (ledger keyed by inode+size, sidecar check).
- THE SYSTEM SHALL ignore audio files, files still growing and the `.jobs` / `.offload` folders.

### US-003: Pull back
- WHEN the operator runs `media_pull.py <name or id>` THE SYSTEM SHALL download that video into the given folder with the existing download helper.

### US-004: Media page
- WHEN `/media` is opened THE SYSTEM SHALL list offloaded items (name, original size, date, YouTube link) under the normal file list; normal files behave as before.
