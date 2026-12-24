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

## Phase 2 and 3 (owner said yes, 2026-12-23: controls, films page, "a respectable dashboard")
### US-005 Controls
- WHEN the user pauses a queue THE SYSTEM SHALL stop its next runs until resumed, and show it paused.
- WHEN the user moves a series, lesson or film to the front THE SYSTEM SHALL publish it next in that queue.
- WHEN the user skips an item THE SYSTEM SHALL take it out of the queue, keep its file, and offer undo.
- WHEN the user retries a failed lesson THE SYSTEM SHALL ask to confirm (a copy may already be on the channel).
- THE SYSTEM SHALL let the user choose 1, 2 or 3 films a day. It stays 1 until the user changes it.
- THE SYSTEM SHALL keep a list of the actions taken, who and when.
### US-006 Films
- THE SYSTEM SHALL show all motion films with picture, title, length and source lesson; play them in the page;
  filter waiting / published / skipped; show views for the published ones.
### US-008 New films (owner, 2026-12-24: "a place where I see what is finished, one by one, as it comes")
- WHEN a film is finished THE SYSTEM SHALL show it first on «الأفلام الجديدة»: picture, video on tap, title, Cairo date and
  time, length, kind with its source, and the count of finished films.
- THE SYSTEM SHALL NOT queue or publish anything from this page.
- WHEN a json is broken or incomplete THE SYSTEM SHALL skip it and still open the page.
### US-007 One look
- Every page behind the login, and the login itself, SHALL share one design, on phone and desktop.
