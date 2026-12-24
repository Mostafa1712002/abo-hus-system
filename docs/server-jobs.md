# Background jobs on the server

Since 2026-12-24 three jobs that used to run on the owner's PC run on `root@7erfa-system.com`. They start with the server and resume from their own files.

| Unit | Does | Result |
|---|---|---|
| `abuhafs-lessons` | audio of the remaining lessons, Whisper, SRT | `lessons/heard/<id>.srt` |
| `abuhafs-bukhari-short` | ten lessons of the second Bukhari commentary, Groq free limit | `bukhari-short/out/<id>.srt` |
| `abuhafs-hadith` | hadith clips: fetch, hear, review, cut. No drawing, no rendering | `hadith/clips/<id>/{voice.wav,words.json,clip.json,review.json}` |
| `abuhafs-jobs-guard` | freezes the three under 1.5 GB of available memory, continues from 2 GB | journal |

Code: `/opt/abuhafs/jobs` (source: `deploy/jobs/` here, and `factory/factory.py` of abuhafs-faith-shorts, branch `feature/animated-shorts`). State: `/var/lib/abuhafsjobs` (lessons, bukhari-short) and `/var/lib/abuhafshadith` (hadith). Shared between them: `/var/lib/abuhafsshare`.

## Look and fetch (from the PC)

```bash
ssh root@7erfa-system.com /opt/abuhafs/jobs/status        # a number after it = more log lines
~/www/abuhafs-pipeline/deploy/jobs/fetch.sh               # finished work to the places it had on the PC
```

`fetch.sh` puts new clips into `~/.cache/abuhafs-hadith/line/clips`, where the film line reads them; `words.json` goes last because it marks a clip as ready. Transcripts go to `~/.cache/abuhafs-srt/heard` and `/mnt/hdd/abuhafs-redo/out`. It deletes nothing. On the server each user packs its own files; here `fetch_unpack.py` refuses links and any name it does not know, and then nothing is copied (`tests/test_jobs_names.py`).

## Transcripts do not reach the site by themselves

On the PC `lessons.py` also wrote each transcript into the site's database. On the server it runs with `NO_APPLY=1` and no database access. To put on the site what `fetch.sh` brought, run on the PC:

```bash
cd ~/.cache/abuhafs-srt && ~/www/videogenerator/.venv/bin/python -c "import lessons; lessons.apply()"
```

It keeps the old text in `/root/abuhafs-srt-old` and remembers what it sent in `heard-applied.txt`.

## Limits

- `abuhafsjobs.slice`: 1.5 cores and 2 GB for all of them, no swap, lowest weight.
- One heavy step at a time: Whisper and `cut` share `/var/lib/abuhafsshare/heavy.lock`. One `claude` at a time: `bin/claude`.
- Measured under these limits: Whisper 1.53 GB, ten minutes of speech in 129 s; `cut` up to 1.15 GB with one window at a time (`CUT_BATCH=1`; with four it was killed at 1.9 GB), about 35 s a clip.
- Two unprivileged users (systemd `DynamicUser`): `abuhafshadith` for the hadith job, which holds the Claude token, and `abuhafsjobs` for the other two. Neither can read the other's files or processes. The group `abuhafsshare` gives both the inbox (read only), the lock and the YouTube mark. The Groq key and the Claude token arrive by `LoadCredential`.
- A setup token cannot read the week's usage, so the percentage brake of the PC does not exist here. The hadith job stops asking when the subscription answers with its limit, and tries again after three hours.

## YouTube

Downloads leave through WARP like the uploader's (`bin/yt-dlp`). YouTube at times refuses that address for hours ("not a bot"); after a refusal none of the jobs asks again for three hours (`/var/lib/abuhafsshare/youtube-refused`). `abuhafs-lessons` ends after three refused pairs and systemd starts it again half an hour later: `activating` in the status is that wait. Audio put in `/var/lib/abuhafsshare/inbox/<youtube id>.m4a` is used first, without asking YouTube.

A download that failed goes to the back of the line. A lesson that is gone from YouTube gets `lessons/heard/<id>.bad` with the reason and is not asked for again.

## Stop, start, change

```bash
systemctl disable --now abuhafs-lessons       # stop one, also after a reboot
systemctl enable --now abuhafs-lessons
```

After a code change copy the file to `/opt/abuhafs/jobs` and restart that unit. `deploy/jobs/install.sh` builds the tools again on an empty machine.
