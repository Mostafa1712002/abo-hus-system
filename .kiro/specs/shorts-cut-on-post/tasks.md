# Tasks: Shorts cut on post

- [x] 1. Schema step `add_cut_on_post_columns` + `srt_window` helper in `src/shorts_cutter.py`
- [x] 2. Worker: flag check, intro offset, enqueue without cut, env-overridable ROOT/DB
- [x] 3. Dispatcher: materialise (copy choice, disk guard, download, cut, review, cleanup)
- [x] 4. Dispatcher: candidate loop that skips/fails per short and keeps posting
- [x] 5. Dispatcher dry-run shows cut-on-post rows
- [x] 6. Tests: enqueue on/off, materialise, skip private parent, 3 attempts, cleanup, old rows
- [x] 7. Real ffmpeg cut test (incl. offset shift)
- [x] 8. Schema step + dispatcher dry-run checked on a copy of the server DB

| Phase | Tasks | Done |
|---|---|---|
| Build + test | 8 | 8 |
