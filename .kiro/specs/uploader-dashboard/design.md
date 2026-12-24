# Design: Uploader dashboard

## Pieces
```
crontab (hourly) -> scripts/dashboard_snapshot.py -> data/dashboard/snapshot.json (tmp + os.replace)
PC lessons job   -> (its own ssh)                 -> data/dashboard/pc.json
src/overview.py  : pure functions over sqlite (mode=ro) + the two JSON files
src/dashboard_app.py : routes only  /  /queue  /inventory  /inventory/{slug}   (/catalog -> /inventory)
templates/{overview,queue,inventory,inventory_series}.html + static/dash.css (no CDN)
```
The old `/` content moves to nowhere: pending.json is dead since 2026-10. `/series`, `/video`, `/media`,
`/logs` stay as they are.

## Buckets (must sum to count(catalog_videos))
| Bucket | Rule |
|---|---|
| published | process_status='uploaded' |
| skipped | process_status='skipped' |
| ready | process pending/failed AND download_status='downloaded' |
| archive | process pending AND download_status='local' (file:// under /opt/abuhafs/archive) |
| source | everything else pending: pending, downloading, failed, source, broken |

## Queues
| Queue | Slots (cron is UTC; show Africa/Cairo via zoneinfo) | Order |
|---|---|---|
| General catalog | lines running catalog_full_worker.py | downloaded+pending, ORDER BY series_slug, ord, id (catalog_full_worker.main) |
| Lanes (5) | lines running local_lane.sh <slugs> | local_feed.main: per slug a downloaded row first, else lowest ord of local/source/broken |
| Motion Shorts | shorts_dispatcher --min-priority 1 | priority DESC, created_at, id, priority>=1 |
| Raw cuts | the #PAUSED line | same, priority 0; count only |
| Downloads | feed_and_advance.sh, */30 | download_status='pending', ORDER BY series_slug, ord, id |
Slots are parsed from `crontab -l` text saved in the snapshot, never typed into code. General catalog and
lanes also pick `downloaded` rows of the same series, so a simulated run marks rows as taken, slot by slot.

## Snapshot fields
generated_at, errors (kind of failure only), queue slots (paused, five schedule fields, script, lane slugs, limit,
min priority; never the command line, it can carry keys), disk, folder sizes (`/opt/abuhafs/*`), pending clip files present,
videos failing repeatedly (id, count since the last success, short reason),
uploads per day from "DONE" lines in catalog_full.log + local_lanes.log (unique by source id), site videos
in no queue (id, title, category; deleted_at is null; matched on youtube_id and reupload_yt_id).

## Data traps
- `download_error` holds success JSON on uploaded rows: show it only for failed/skipped.
- `ord` is 0 on many rows: never infer a missing lesson from ord.
- feed_and_advance.sh resets failed to pending: download health comes from the log only.
- catalog_download.log has no timestamps: the last good download comes from `downloaded_at`
  (download_quality != 'local'), and failures cannot be put on a day.
- A row that failed while publishing is downloaded + failed: it counts as ready, but no worker takes it.
- tarweig cold storage is retired; do not show or contact it.

## Approaches considered
Extend this dashboard (chosen: login, DB and nav exist) / a Filament page on the site (other database,
other app) / a new app (login and hosting again).

# Phase 2 and 3

## Data (all additive; created by the code when missing, like ensure_shorts_table)
- `catalog_videos.priority INTEGER NOT NULL DEFAULT 0`. Every reader orders `priority DESC, series_slug, ord, id`
  (catalog_full_worker, catalog_download_worker, overview); local_feed keeps its slug order and uses
  `priority DESC, ord, id` inside a slug.
- `catalog_shorts.priority` exists: motion films are >=1. To the front = max(priority of pending films)+1.
- `queue_controls(key TEXT PRIMARY KEY, value TEXT, updated_at)`: `paused:catalog`, `paused:lane:<first slug>`,
  `paused:motion`, `paused:clips`, `paused:downloads` = 1; `motion_per_day` = 1..3.
- `dashboard_actions(id, at, user_id, action, target, before_json, undone_at)`: undo restores `before_json`,
  only when the row was not changed since.

## Workers
`src/controls.py` (sqlite only, no web imports): paused(con, key), per_day(con). Read at the start of each run by
catalog_full_worker (no --series), local_lane.sh/local_feed, shorts_dispatcher, feed_and_advance.sh.
A database error while reading a control means "not paused", so a dashboard bug can never stop publishing.
Films per day: cron has three lines, `--min-priority 1 --limit 1 --slot 1|2|3` (20:00, 14:00, 17:00 UTC);
a run with slot > motion_per_day exits. A line without --slot behaves as today.

## Web
POST only, `is_admin`, same-origin check on the Origin header, 303 back. No GET changes anything.
Ids are looked up in the queue they are said to be in; anything else is 404/409. Playing and pictures go
through the login, by film id, never by a path from the request.

## Views
Snapshot asks videos.list (key in config.json, 50 ids a call) for the published films and the last 60 days of lessons.

# Phase 4: new films
`/opt/abuhafs/films_ready/<id>.{mp4,jpg,json}` (json last, by rename) -> `overview.ready_films` -> `/new-films`,
`/new-films/{id}/video` (the same range code as `/films`) and `/new-films/{id}/picture`. No database, no buttons.
The folder is untrusted input: strict id, no path from the json, no link out of the folder. The unit gets it read-only
(`ReadOnlyPaths`), because it runs as root. The address is not under `/films/`, so the menu marks one page only.
