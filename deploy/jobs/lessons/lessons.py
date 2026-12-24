"""Lessons with no YouTube captions: audio (this machine) -> Whisper on the channel's server, lowest priority -> SRT -> the same compare-and-apply as the captions.
Empty ones first, then the worst texts: the old texts are bad all through, not only where they loop, so the whole lesson is heard. Resumes from heard/<id>.srt. Starts working only when the Shorts line leaves the listener free.
On the server: LESSONS_DIR = the state, ASR_CMD = the listener next door, INBOX = audio already there (<youtube id>.m4a), NO_APPLY=1 = write heard/<id>.srt and leave the site alone."""
import json, os, re, subprocess as sp, sys, tempfile, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from odd import FOREIGN, odd, words
from splice_loops import cues, dump, splice
B = Path(os.environ.get('LESSONS_DIR') or Path.home() / '.cache/abuhafs-srt'); HERE = os.environ.get('ASR_CMD'); INBOX = Path(os.environ.get('INBOX', '/nonexistent')); O = B / 'heard'; O.mkdir(exist_ok=True)
def busy(): return not HERE and sp.run(['pgrep', '-f', '(loop.sh "?|factory.py )listen'], capture_output=True).returncode == 0
def failed(i): f = B / 'failed' / i; return f.stat().st_mtime if f.exists() else 0      # a refused download goes behind the ones not asked for yet
def rows():
    R = [l.split('\t') for l in (B / 'nocap-state.tsv').read_text().split('\n') if l]
    R = [r for r in R if r[3] != 'ok' and not (O / f'{r[0]}.srt').exists() and not (O / f'{r[0]}.bad').exists()]
    has = lambda r: (B / 'old' / f'{r[0]}.srt').exists()
    return sorted(R, key=lambda r: (not (INBOX / f'{r[1]}.m4a').exists(), failed(r[0]), has(r), -odd(old(r[0]))))
def srt(W):
    """8-10 words a cue, or a pause: the shape the site already uses"""
    out, cur = [], []
    for w, a, b in W:
        if cur and (len(cur) >= 10 or a - cur[-1][2] > 0.9): out.append(cur); cur = []
        cur.append((w.strip(), a, b))
    if cur: out.append(cur)
    t = lambda s: f'{int(s // 3600):02d}:{int(s % 3600 // 60):02d}:{int(s % 60):02d},{int(s * 1000 % 1000):03d}'
    return '\n\n'.join(f'{i}\n{t(c[0][1])} --> {t(max(c[-1][2], c[0][1] + .5))}\n' + ' '.join(w for w, _, _ in c) for i, c in enumerate(out, 1)) + '\n'
def cuts(sil, dur, step=600, slack=60):
    """where to part a long lesson: the pause nearest each ten-minute mark, the mark itself when there is none"""
    out, at = [], 0
    while dur - at > step + 2 * slack:
        m = at + step; at = min((x for x in sil if abs(x - m) <= slack), key=lambda x: abs(x - m), default=m); out.append(at)
    return out
def prep(i, yt, out):
    """audio of the minutes to hear -> out/<id>_NNN.ogg; returns their places, or why not"""
    with tempfile.TemporaryDirectory() as td:
        for wait in (0, 30):       # YouTube refuses a download now and then; the second try usually passes
            time.sleep(wait)
            r = sp.run([str(B / 'yt/bin/yt-dlp'), '-q', '--no-warnings', '--no-playlist', '--js-runtimes', 'node', '-f', 'ba[ext=m4a]/ba', '-o', f'{td}/a.%(ext)s', '--', yt], capture_output=True, text=True, timeout=1800)
            src = next((x for x in Path(td).glob('a.*') if x.suffix != '.part'), None)
            if src or '403' not in r.stderr: break
        if not src: return r.stderr.strip()[-160:]
        dur = float(sp.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', src], capture_output=True, text=True, check=True).stdout)
        e = sp.run(['nice', 'ffmpeg', '-nostdin', '-hide_banner', '-i', src, '-vn', '-ac', '1', '-ar', '16000', '-af', 'silencedetect=n=-32dB:d=0.4', '-f', 'null', '-'], capture_output=True, text=True, check=True).stderr
        sil = [float(a) - float(b) / 2 for a, b in re.findall(r'silence_end: ([\d.]+) \| silence_duration: ([\d.]+)', e)]
        at = [0, *cuts(sil, dur), dur]; segs = list(zip(at, at[1:]))      # ten-minute pieces: a whole lesson at once takes more than the server's 3.5 GB cap
        for k, (a, b) in enumerate(segs):
            sp.run(['nice', 'ffmpeg', '-nostdin', '-v', 'error', '-y', '-ss', f'{a:.3f}', '-t', f'{b - a:.3f}', '-i', src, '-vn', '-ac', '1', '-ar', '16000', '-c:a', 'libopus', '-b:a', '24k', f'{out}/{i}_{k:03d}.ogg'], check=True)
        return segs
def old(i): f = B / 'old' / f'{i}.srt'; return f.read_text(encoding='utf-8') if f.exists() else ''
def hear(td):
    if HERE: sp.run([HERE, td], check=True); return
    r = sp.run(['ssh', '-o', 'ServerAliveInterval=30', 'root@7erfa-system.com', """set -e; exec 3>&1 1>&2; J=$(mktemp -d /opt/abuhafs/asr/lesson.XXXXXX); trap 'rm -rf "$J"' EXIT; tar xf - -C "$J"
systemd-run --quiet --pipe --wait --collect -p WorkingDirectory=/opt/abuhafs/asr -p Nice=19 -p CPUWeight=10 -p CPUQuota=300% -p MemoryMax=3500M -E ASR_VAD=1 -E HF_HOME=/opt/abuhafs/asr/hf -E HF_HUB_OFFLINE=1 -E HOME=/opt/abuhafs/asr /opt/abuhafs/asr/venv/bin/python asr.py "$J" </dev/null
rm -f "$J"/*.ogg; tar cf - -C "$J" . >&3"""], input=sp.run(['tar', 'cf', '-', '-C', td, '.'], capture_output=True, check=True).stdout, capture_output=True)
    if r.returncode: raise SystemExit('server: ' + r.stderr.decode()[-300:])
    sp.run(['tar', 'xf', '-', '-C', td], input=r.stdout, check=True)
def keep(i, segs, td):
    W = [[w, x + a, y + a] for k, (a, _) in enumerate(segs) for w, x, y in json.loads((Path(td) / f'{i}_{k:03d}.json').read_text())
         if not FOREIGN.search(w)]      # a word in foreign letters is the listener's guess at a noise
    if len(W) < 60: (O / f'{i}.bad').write_text(f'{len(W)} words'); return 'too few words'
    new = srt(W); was, now = odd(old(i)), odd(new)
    c = [x[2] for x in cues(old(i))]; full = sum(len(x.split()) for x, y in zip(c, [''] + c) if x != y)      # a loop counts once
    how = 'whole'
    if c and not (was >= .15 and now < was) and len(words(new)) < 1.3 * full: new = dump(splice(old(i), new)[0]); how = 'only its loops'
    (O / f'{i}.srt').write_text(new, encoding='utf-8'); return f'{how}, {segs[-1][1] / 60:.0f} min, odd words {was:.2f} -> {now:.2f}'
def gone(e): return bool(re.search('has been removed|private video|video unavailable|account .* terminated', e, re.I)) and 'try again later' not in e.lower()
def prep_group(g):
    td = tempfile.TemporaryDirectory(); got = {}
    for i, yt, *_ in g:
        got[i] = prep(i, yt, td.name)
        if isinstance(got[i], str):
            print(time.strftime('%F %T'), i, yt, got[i], flush=True)
            (B / 'failed').mkdir(exist_ok=True); (B / 'failed' / i).touch()
            if gone(got[i]): (O / f'{i}.bad').write_text(got[i])      # taken off YouTube: do not ask for it at every start
    return td, {i: s for i, s in got.items() if not isinstance(s, str)}, list(got)
def films():      # the finished films are on this PC only; the dashboard reads their count from this
    F = Path.home() / '.cache/abuhafs-factory'; made = list((F / 'out').glob('*.mp4')); ok = 0
    for p in made:
        q = F / 'clips' / p.stem / 'qa.json'; ok += q.exists() and bool(json.loads(q.read_text()).get('ok'))
    return json.dumps({'at': time.strftime('%FT%T%z'), 'films_made': len(made), 'films_ready': ok, 'target': 1000, 'gb': round(sum(p.stat().st_size for p in made) / 2**30, 1)})
def sendable(p): return bool(re.fullmatch('[A-Za-z0-9_-]{1,64}', p.stem)) and p.is_file() and not p.is_symlink()      # these names go on a command line
def apply():
    done = set((B / 'heard-applied.txt').read_text().split()) if (B / 'heard-applied.txt').exists() else set()
    new = [p for p in O.glob('*.srt') if p.stem not in done and sendable(p)]
    if not new: return
    h = 'root@7erfa-system.com'; t = f'/tmp/srtfix-heard-{int(time.time())}'
    tar = sp.run(['tar', 'czf', '-', '-C', str(O), '--', *[f'./{p.name}' for p in new]], capture_output=True, check=True).stdout
    sp.run(['ssh', h, f'mkdir {t} && tar xzf - -C {t} --no-same-owner'], input=tar, check=True); sp.run(['scp', '-q', str(B / 'apply.py'), f'{h}:/root/abuhafs-srt-apply.py'], check=True); sp.run(['scp', '-q', str(B / 'splice_loops.py'), f'{h}:/root/splice_loops.py'], check=True)
    r = sp.run(['ssh', h, f'cat > /opt/abuhafs/youtube-auto-uploader/data/dashboard/pc.json; WHOLE=1 /opt/abuhafs/youtube-auto-uploader/venv/bin/python /root/abuhafs-srt-apply.py {t}; rm -rf {t}'], input=films(), capture_output=True, text=True, check=True); print(r.stdout[-600:], flush=True)
    with open(B / 'heard-applied.txt', 'a') as f: f.write(''.join(p.stem + '\n' for p in new))
if __name__ == '__main__':
    while busy(): time.sleep(300)
    R = [[i, yt] for i, yt in zip(sys.argv[1::2], sys.argv[2::2])] or rows(); G = [R[k:k + 2] for k in range(0, len(R), 2)]
    with ThreadPoolExecutor(1) as ex:      # the next two are fetched while the server hears these
        nxt = ex.submit(prep_group, G[0]); refused = 0
        for k in range(len(G)):
            td, ok, all_ = nxt.result()
            refused = 0 if ok or all((O / f'{i}.bad').exists() for i in all_) else refused + 1
            if refused > 2: raise SystemExit('YouTube refuses this machine now')
            if k + 1 < len(G): nxt = ex.submit(prep_group, G[k + 1])
            if not ok: td.cleanup(); continue
            t = time.time(); hear(td.name)
            for i, segs in ok.items(): print(time.strftime('%F %T'), i, keep(i, segs, td.name), flush=True)
            print(f'group {k + 1} of {len(G)} heard in {time.time() - t:.0f}s', flush=True); td.cleanup()
            if not os.environ.get('NO_APPLY'): apply()
