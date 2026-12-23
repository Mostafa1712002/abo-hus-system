# Tasks: animated Shorts

## Decisions (owner)
- [x] Pause raw-cut Shorts during the pilot (recommended)
- [x] Post the finished style-A Shorts (recommended)
- [x] Owner 2026-12-22: go with the recommendations; planning, text and shots are done by Claude on the subscription, not the paid API

## Phase 1: pilot, 12 clips (6 A + 6 B, alternating, one a day)
- [x] Recheck text of 6 A clips against the audio (06 shows «أن أن يوفقك» at 16.3 s; caption contrast there is weak)
- [ ] Pick 6 B segments: 2 prayer, 2 yaqeen/rizq, 1 Companions, 1 everyday question
- [x] First B sample (b01, doubt about wudu) built and sent to the owner
- [x] 2026-12-22: 7 ready clips queued as priority rows 3247-3253, first one posted and checked live (yM_nYuWvkYE)
- [x] Priority column + ready-mp4 rows in the dispatcher, with test; deploy; first post supervised
- [x] Pause the raw-cut cron
- [ ] Meanwhile: bank of 60 checked segments (text + audio only, no render)

## Phase 1b: volume (owner 2026-12-22: at least 1000 clips, each in a different, expressive style)
- [x] Line in ~/www/abuhafs-faith-shorts/factory: pick -> review -> cut + second hearing -> hear -> board -> look -> render -> qa; state in ~/.cache/abuhafs-factory
- [x] Render on the videogen server, download, delete there (one connection per batch)
- [x] Run until 1000 clips pass; report the real count and the reasons for rejects (2026-12-23 15:18: 1,004 passed, 462 lessons, 24 rejected by the last look)
- [ ] Before publishing: give the 26 repeated titles their own title
- [ ] Finished films stay local; they enter the live queue at the pace the gate allows

## Phase 2: gate
- [ ] Day-7 numbers per clip, compare with median 8 / max 31, decide per design.md

## Phase 3: scale the winner
- [ ] Render from the bank in batches of 15-20, queue always 2 weeks ahead, 2 then 3 a day
- [ ] Weekly report: best 3, worst 3, next batch's topics follow the winners

| Phase | Status |
|---|---|
| 1 | In progress |
| 2 | - |
| 3 | - |
