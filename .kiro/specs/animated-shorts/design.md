# Design

Reuse only: `~/www/abuhafs-faith-shorts/make.py` (segment, text, denoise, align, stills, GPU motion, render) and
`~/www/videogenerator/worker/quick_kit` + `claudedocs/MOTION_RULES.md` (Remotion). No new engine.

## Styles in the pilot
- A «scene»: cinematic stills/moving shots + word captions. 12 finished, unposted, in ~/Videos/abuhafs-faith-shorts-2026-11-07.
- B «motion»: Remotion, objects drawn as the sheikh names them (lists, comparisons, timelines, numbers). To build.

## Clip shape
20-45 s. First sentence is the question or the surprise, with no intro card. One idea. Title = the viewer's question.

## Line per clip
pick -> text from listening (never the catalog SRT alone) -> verse/hadith check -> denoise + align -> shots -> render
-> contact sheet review -> fresh-reader grammar pass -> queue

## Queue
`catalog_shorts` has 994 pending rows, oldest first, at up to 6 a day: a new row would wait about 165 days.
Add `priority INTEGER DEFAULT 0`, order by priority DESC, and accept a ready mp4. First post supervised with `--short-id`.
The dispatcher also posts to Facebook and Telegram. Instagram fails today (400, account id/permission): separate fix.

## Where it runs
Render on the PC (server has 4 cores / 7 GB). GPU box: one job at a time, production first.
Cost: about $0.10 per clip for style A last time (Gemini checks); style B unmeasured, measure on the first clip.

## Measuring
Views, likes, comments by API at day 7. Viewed-vs-swiped from Studio: the token's scopes do not include Analytics.
Known confound: raw cuts stop at the same time as the new style starts.

## Gate (each clip at age 7 days)
- Pass: a style's median >= 40 views and at least one clip >= 300 -> 2 a day, then 3 if the median holds for two weeks.
- Middle: median 16-39 -> change the opening/title, 6 more clips.
- Fail: median < 16 -> stop that style.

## Risk
YouTube's "inauthentic content" rule bars monetization of mass-produced templated videos: vary scenes and layouts.
