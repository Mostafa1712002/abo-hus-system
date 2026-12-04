# Design: Shorts cut on post

## Flow
```
catalog_full_worker (flag on)                 shorts_dispatcher (every 4 h, --limit 1)
  prepend_intro -> intro_offset                  pool: old rows reviewed as today,
  skip cut_all_shorts                                  cut_on_post rows unscored (6.0)
  enqueue row per clip:                          for each candidate until `limit` posted:
    cut_on_post=1, mp4_path NULL,                  cut_on_post? -> materialise():
    clip_start/end, clip_srt (window),               pick copy (reupload public/unlisted
    intro_offset, cut_settings_json                    -> offset; else source; else SKIP)
                                                     disk guard -> download -> cut_clip
                                                     -> review (under -> rejected)
                                                   post_one_short (unchanged)
                                                   finally: rmtree(work dir)
```

## Schema (idempotent ALTERs, `src/shorts_cutter.add_cut_on_post_columns`)
| column | type | meaning |
|---|---|---|
| cut_on_post | INTEGER DEFAULT 0 | 1 = no file yet, cut at post time |
| clip_start, clip_end | REAL | clip times in the SOURCE lecture timeline |
| clip_srt | TEXT | SRT blocks overlapping the clip, original timestamps |
| intro_offset | REAL | seconds the re-upload is ahead of the source (NULL = unknown) |
| cut_settings_json | TEXT | aspect, burn_subtitles, subtitle_font_size, word_level_captions, caption_font_name |
| cut_attempts | INTEGER DEFAULT 0 | failed materialise attempts |

## Decisions
- Captions are stored as the SRT window in the row, not as a path: `output/srt` is cleaned by
  `src/cleanup.py`, and the catalog MySQL is not needed at post time. The cut crops the SRT to
  the clip anyway, so a window gives the same result. `srt_window(text, start, end, shift)`
  also applies the intro offset when the re-upload is used.
- Intro offset = duration(with-intro file) - duration(lecture), probed at enqueue; 0 when
  `prepend_intro` returned the original. Probe failure -> NULL -> only the source copy may be used.
- Copy choice: re-upload first (it IS the file the clip was planned on, plus the intro);
  source only when the lecture was not a local archive file. Privacy read with one
  `videos.list(part=status)` call (1 quota unit), cached per parent per run.
- Review/score: `review_short` needs the mp4, so for file-less rows it runs after the cut.
  Output name stays `<source id>_short_NN.mp4` like today, so the review behaves exactly as
  today (see report: it never finds `words.json` today either).
- Text rewrite (`rewrite_short_texts.py`) only reads texts + SRT: unchanged.
- Work dir: `shorts.materialize_dir` (default `/opt/abuhafs/catalog_shorts/_materialize`),
  one sub-dir per short, removed in `finally`.
- A post failure after a successful cut is handled as today (status failed).

## Review follow-ups
- `--short-id N` limits a run to one short: use it for the first supervised run, because
  file-less rows score 6.0 like the pre-cut backlog and the stable sort keeps them behind it.
- A failed privacy API call is a skip, not a counted attempt.
- The work dir is wiped before each download (a killed run could leave a half file that
  yt-dlp would take as finished).
