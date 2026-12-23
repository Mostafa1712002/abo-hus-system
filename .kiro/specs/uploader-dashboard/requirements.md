# Requirements: Uploader dashboard

## Overview
One place that shows everything about the uploader: what goes out next, what we hold, what is
missing, how much space is left, and what is stuck. Requested 2026-12-23. Lives in the existing
dashboard (https://abuhafs.7erfa-system.com, FastAPI, already behind login).

## Problems in the current pages (checked on live 2026-12-23)
- `/` reads `output/pending.json`; the `videos` table is empty. It shows nothing useful.
- `/catalog` counts done as downloaded+skipped and processed as `done`; the real values are
  `archived` / `uploaded`, so 1,911 published lessons do not show as progress.
- Nothing shows the queue order, times, stuck downloads, empty lanes, disk or the Shorts queue.

## User stories
### US-001 Queue
- WHEN the user opens the queue page THE SYSTEM SHALL list the next uploads with Cairo time, queue
  name, series and title, in the same order the workers pick them.
- WHEN a queue is paused in crontab THE SYSTEM SHALL label it paused, with its count, not "next".
- WHEN a slot has nothing ready THE SYSTEM SHALL show the slot as empty.

### US-002 Have / do not have
- THE SYSTEM SHALL put every catalog row in exactly one bucket: published, on the server (archive),
  ready to publish, only on the source channel, skipped. Buckets sum to the row count.
- THE SYSTEM SHALL list site videos that are in no queue at all.
- WHEN the user searches or filters by state THE SYSTEM SHALL narrow the per-series table; a series
  opens to its lessons with each lesson's state and YouTube link.

### US-003 Space
- THE SYSTEM SHALL show server disk used/free, what our folders take, and the films on the PC.

### US-004 Needs attention
- WHEN downloads fail repeatedly for the same video, a lane is empty, the ready buffer is low, disk
  is under 20 GB free, or a snapshot is older than 3 hours THE SYSTEM SHALL say so at the top.

## Non-functional
- Read-only in v1. No du, ssh or MySQL inside a request (shared box, swap full, one worker).
- Labels only, no helper text. Works on a phone. Behind the existing login.
