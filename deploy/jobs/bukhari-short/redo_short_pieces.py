#!/usr/bin/env python3
"""Second listening of a lesson in short pieces (Groq turbo, free limit). Local files only.

Ten-minute pieces drop sentences; four-minute pieces cut at pauses do not.
usage: redo_short_pieces.py SITE_ID:YOUTUBE_ID ...     resumes from pieces/<id>/*.json
"""
import json, os, re, subprocess as sp, sys, time
from pathlib import Path
import requests

BASE = Path(os.environ.get('REDO_DIR', '/mnt/hdd/abuhafs-redo'))
sys.path.insert(0, str(Path.home() / '.claude/skills/transcribe/scripts'))
from transcribe import GROQ_URL, build_srt, load_key


def cuts(sil, dur, step=240, slack=40):
    out, at = [0.0], 0
    while dur - at > step + slack:
        m = at + step
        at = min((x for x in sil if abs(x - m) <= slack), key=lambda x: abs(x - m), default=m)
        out.append(at)
    return out + [dur]


def hear(piece, key):
    while True:      # the free limit gives one request back every 14 minutes: wait for it, never pay
        try:
            with open(piece, 'rb') as f:
                r = requests.post(GROQ_URL, headers={'Authorization': f'Bearer {key}'}, files={'file': (piece.name, f, 'audio/ogg')}, timeout=300,
                                  data={'model': 'whisper-large-v3-turbo', 'response_format': 'verbose_json', 'language': 'ar', 'timestamp_granularities[]': 'segment'})
        except requests.RequestException as e:      # a dropped connection must not end a twelve-hour job
            print('  connection dropped, again in 60 s:', type(e).__name__, flush=True)
            time.sleep(60)
            continue
        if r.status_code == 200:
            return r.json(), r.headers.get('x-ratelimit-remaining-requests')
        why = re.sub(r'org_\w+', 'org', r.text)[:300]
        wait = float(r.headers.get('retry-after') or 0)
        if r.status_code != 429 or wait > 3600:
            sys.exit(f'stopped {r.status_code}, retry after {wait:.0f}s: {why}')
        print('  limit, waiting', wait, flush=True)
        time.sleep(max(wait, 10) + 2)


def main():
    key = load_key()
    for item in sys.argv[1:]:
        i, yt = item.split(':', 1)
        audio, D = BASE / f'audio/{i}.m4a', BASE / f'pieces/{i}'
        D.mkdir(parents=True, exist_ok=True)
        if not audio.exists():
            sp.run([str(Path.home() / '.cache/abuhafs-srt/yt/bin/yt-dlp'), '-q', '--no-warnings', '--no-playlist', '--js-runtimes', 'node', '-f', 'ba[ext=m4a]/ba', '-o', str(audio), '--', yt], check=True)
        dur = float(sp.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', audio], capture_output=True, text=True, check=True).stdout)
        e = sp.run(['nice', 'ffmpeg', '-nostdin', '-hide_banner', '-i', audio, '-vn', '-ac', '1', '-ar', '16000', '-af', 'silencedetect=n=-32dB:d=0.4', '-f', 'null', '-'], capture_output=True, text=True, check=True).stderr
        at = cuts([float(a) - float(b) / 2 for a, b in re.findall(r'silence_end: ([\d.]+) \| silence_duration: ([\d.]+)', e)], dur)
        segs = []
        for k, (a, b) in enumerate(zip(at, at[1:])):
            j = D / f'{k:03d}.json'
            if not j.exists():
                o = D / f'{k:03d}.ogg'
                sp.run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-ss', f'{a:.3f}', '-t', f'{b - a:.3f}', '-i', audio, '-vn', '-ac', '1', '-ar', '16000', '-c:a', 'libopus', '-b:a', '32k', o], check=True)
                got, left = hear(o, key)
                t = j.with_suffix('.tmp'); t.write_text(json.dumps(got, ensure_ascii=False)); t.replace(j); o.unlink()      # whole or not at all: the PC may go off here
                print(i, k + 1, 'of', len(at) - 1, len(got['text'].split()), 'words, requests left', left, flush=True)
            segs += [{'start': s['start'] + a, 'end': s['end'] + a, 'text': s['text']} for s in json.loads(j.read_text())['segments']]
        (BASE / f'out/{i}.srt').write_text(build_srt(segs), encoding='utf-8')
        print(i, 'done', sum(len(s['text'].split()) for s in segs), 'words', flush=True)


if __name__ == '__main__':
    main()
