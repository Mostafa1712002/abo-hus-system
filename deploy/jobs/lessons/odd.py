"""share of words the good captions hardly know: 2-4% in captions, 11-14% in a clean hearing, 20-50% in the old broken texts"""
import collections, json, re
from pathlib import Path
from splice_loops import cues
B = Path(__file__).parent; F = B / 'vocab.json'
FOREIGN = re.compile('[^\\W\\d_\u0600-\u06ff\ufb50-\ufefc]')
norm = lambda w: re.sub('[^\u0621-\u064a]', '', re.sub('[أإآ]', 'ا', re.sub('[\u064b-\u0652]', '', w)))
words = lambda t: [w for c in cues(t) for w in c[2].split()]
if not F.exists():
    V = collections.Counter()
    for d in B.glob('clean-*'):
        for f in d.glob('*.srt'): V.update(set(map(norm, words(f.read_text(errors='replace')))))
    F.write_text(json.dumps([w for w, n in V.items() if n >= 3], ensure_ascii=False))
KNOWN = set(json.loads(F.read_text()))
def odd(t):
    w = [x for x in words(t) if FOREIGN.search(x) or norm(x)]; return sum(bool(FOREIGN.search(x)) or norm(x) not in KNOWN for x in w) / max(1, len(w))
