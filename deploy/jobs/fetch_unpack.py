"""fetch_unpack.py DIR < tar            plain files with known names into the fresh folder DIR; a link or any other name ends it, nothing is copied
fetch_unpack.py --place DIR HEARD OUT CLIPS   from DIR to where they belong; a clip only when it is whole, its words.json last (the film line's sign)"""
import json, re, shutil, sys, tarfile
from pathlib import Path
KNOWN = re.compile(r'(?:lessons/heard|bukhari-short/out)/[A-Za-z0-9_-]{1,64}\.(?:srt|bad)|hadith/clips/[A-Za-z0-9_-]{1,64}/(?:(?:clip|review|heard|hear|words)\.json|voice\.wav|reject\.txt)')
MOST = 100 * 2**20

def unpack(stream, to):
    with tarfile.open(fileobj=stream, mode='r|', ignore_zeros=True) as t:      # two archives, one after the other
        for m in t:
            if not m.isreg() or not KNOWN.fullmatch(m.name) or m.size > MOST: raise SystemExit(f'refused, nothing copied: {m.name!r}')
            p = Path(to) / m.name; p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, 'xb') as f: shutil.copyfileobj(t.extractfile(m), f)

def place(src, heard, out, clips):
    def put(p, d): d.mkdir(parents=True, exist_ok=True); t = d / f'.{p.name}.part'; shutil.copyfile(p, t); t.replace(d / p.name)
    n = {'lessons': 0, 'bukhari': 0, 'clips ready': 0, 'clips refused': 0}
    for a, d, k in (('lessons/heard', heard, 'lessons'), ('bukhari-short/out', out, 'bukhari')):
        for p in sorted((Path(src) / a).glob('*')): put(p, Path(d)); n[k] += p.suffix == '.srt'
    for c in sorted((Path(src) / 'hadith/clips').glob('*')):
        d = Path(clips) / c.name
        if (c / 'reject.txt').exists(): put(c / 'reject.txt', d); n['clips refused'] += 1; continue
        if not all((c / f).exists() for f in ('words.json', 'clip.json', 'review.json', 'voice.wav')): continue      # not finished yet
        json.loads((c / 'words.json').read_text())
        for p in sorted(c.iterdir(), key=lambda p: p.name == 'words.json'): put(p, d)
        n['clips ready'] += 1
    print(', '.join(f'{k} {v}' for k, v in n.items()))

if __name__ == '__main__':
    if sys.argv[1] == '--place': place(*sys.argv[2:])
    else: unpack(sys.stdin.buffer, sys.argv[1])
