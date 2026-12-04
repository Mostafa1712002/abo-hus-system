# Requirements: Shorts cut on post

## Overview
Cut clips wait months on disk for their posting slot (808 files, 9.9 GB on 2026-12-04).
With `shorts.cut_on_post` on, the worker only records how to cut each short; the
dispatcher cuts it on its posting day, posts it and deletes everything it downloaded.

## User stories

### US-001: Enqueue without cutting
**As** the operator **I want** processed lectures to enqueue their shorts without an mp4
**so that** queued shorts take no disk space.
- WHEN a lecture is processed AND `shorts.cut_on_post` is true THE SYSTEM SHALL insert one `catalog_shorts` row per planned clip with `mp4_path` NULL, `cut_on_post`=1, clip start/end, the clip's SRT window, the intro offset of the re-upload and the cut settings, and SHALL NOT write any clip file.
- WHEN `shorts.cut_on_post` is false or missing THE SYSTEM SHALL cut and enqueue exactly as before.
- THE SYSTEM SHALL add the new columns with an idempotent schema step run by both the worker and the dispatcher.

### US-002: Materialise on the posting day
**As** the operator **I want** the dispatcher to cut a file-less short just before posting it.
- WHEN the dispatcher picks a pending row with `cut_on_post`=1 THE SYSTEM SHALL download the parent lecture, cut the clip with `cut_clip` and the stored settings (blurred-pad 9:16, burned captions), review it, post it exactly like a pre-cut short, and delete the clip and the lecture afterwards, also on failure.
- WHEN the re-upload (`reupload_yt_id`) is public or unlisted THE SYSTEM SHALL pull it and shift clip times and captions by the stored intro offset.
- WHEN the re-upload is not pullable yet AND the lecture came from a downloadable source (not `download_quality='local'`, not an `L-` id) THE SYSTEM SHALL pull the source `youtube_id` with no offset.
- WHEN neither copy can be pulled THE SYSTEM SHALL skip that short this run without counting an attempt and try the next candidate.
- WHEN the review of the cut clip says `under` THE SYSTEM SHALL mark the row `rejected` (as today) and try the next candidate.

### US-003: Failures
- WHEN a download or cut fails THE SYSTEM SHALL keep the row pending, store a readable `last_error` and increase `cut_attempts`.
- WHEN `cut_attempts` reaches 3 THE SYSTEM SHALL mark the row `failed`.
- WHEN one short fails THE SYSTEM SHALL continue with the next candidate in the same run.

### US-004: Disk guard
- WHEN free disk on the work dir is below `shorts.materialize_min_free_gb` (default 5) THE SYSTEM SHALL not download, log it, and stop materialising this run.
- THE SYSTEM SHALL never leave a partial download behind.

### US-005: Old rows
- WHEN a pending row has `cut_on_post`=0 THE SYSTEM SHALL review and post it exactly as before.

## Non-functional
- Default off: merging changes nothing until the flag is set.
- No new dependencies. Paths stay the server paths unless `ABUHAFS_ROOT` / `ABUHAFS_DB` are set (tests).
- At most `shorts.materialize_max_per_run` (default 3) downloads per run, so the flock is not held for hours.
