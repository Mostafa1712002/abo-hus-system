# Tasks: Uploader dashboard

## Phase 1: read-only dashboard
- [x] 1.1 `scripts/dashboard_snapshot.py` + `src/overview.py` (buckets, queues, alerts)
- [x] 1.2 Pages: overview, queue, inventory, series; nav; `/catalog` redirect
- [x] 1.3 Tests: buckets sum to total; next items equal the workers' own selection; empty lane; stale snapshot
- [x] 1.4 Local run on a DB copy, phone + desktop screenshots, Arabic text review
- [x] 1.5 Deploy (bundle), hourly cron, restart abuhafs-dashboard only, check live logged in
- [x] 1.6 PC films JSON sent on the transcripts job's own connection
- [x] 1.7 docs/dashboard.md rewritten

## Phase 2: controls (owner approved 2026-12-23)
- [x] 2.0 Three empty lane times given to the general catalog (crontab backup /root/crontab.bak.lanes.20261223)
- [x] 2.1 `src/controls.py`, priority column, workers obey pause / order / films per day
- [x] 2.2 Buttons: pause, to the front, skip, retry, films per day, undo, list of actions
- [x] 2.3 Tests: each worker obeys; undo; not admin, cross-origin and wrong-queue requests refused
- [x] 2.4 Deploy, try each control on live and put it back

## Phase 3: films and one look
- [x] 3.1 Films page: play, filter, views
- [x] 3.2 All 1,000+ films with own title, picture and order copied to the server and queued, 1 a day
- [x] 3.3 Old pages in the same design; dead ones removed
- [x] 3.4 Site videos in no queue: add button

## Phase 4: new films (owner, 2026-12-24)
- [x] 4.1 Page, video and picture routes, menu entry; test for bad json, leading dash, path tricks
- [x] 4.2 Local check in Chrome, phone and desktop
- [x] 4.3 Live: folder, read-only for the dashboard, first three films, check signed in and out

| Phase | Tasks | Done |
|---|---|---|
| 1 | 7 | 7 |
| 2 | 5 | 4 |
| 3 | 4 | 3 |
| 4 | 3 | 3 |
