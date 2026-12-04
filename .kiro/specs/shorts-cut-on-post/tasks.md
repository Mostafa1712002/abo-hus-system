# Tasks: Shorts cut on post

- [ ] 1. Schema step `add_cut_on_post_columns` + `srt_window` helper in `src/shorts_cutter.py`
- [ ] 2. Worker: flag check, intro offset, enqueue without cut, env-overridable ROOT/DB
- [ ] 3. Dispatcher: materialise (copy choice, disk guard, download, cut, review, cleanup)
- [ ] 4. Dispatcher: candidate loop that skips/fails per short and keeps posting
- [ ] 5. Dispatcher dry-run shows cut-on-post rows
- [ ] 6. Tests: enqueue on/off, materialise, skip private parent, 3 attempts, cleanup, old rows
- [ ] 7. Real ffmpeg cut test (incl. offset shift)
- [ ] 8. Schema step + dispatcher dry-run checked on a copy of the server DB

| Phase | Tasks | Done |
|---|---|---|
| Build + test | 8 | 0 |
