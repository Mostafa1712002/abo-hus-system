#!/usr/bin/env python3
"""Keep the site's transcript; only its looping or empty stretches take the re-transcribed text of the same minutes.

usage: splice_loops.py OLD.srt NEW.srt OUT.srt   (prints each replaced stretch)
"""
import re, sys

T = r'(\d+):(\d+):(\d+)[,.](\d+)'


def cues(s):
    r = re.findall(T + r'\s*-->\s*' + T + r'[^\n]*\n(.*?)(?=\n\s*\n|\Z)', s.replace('\r', ''), re.S)
    f = lambda a: int(a[0]) * 3600 + int(a[1]) * 60 + int(a[2]) + int(a[3].ljust(3, '0')[:3]) / 1000
    return [(f(x[:4]), f(x[4:8]), x[8].strip()) for x in r]


def stretches(c, loop=6, hole=45):
    out, i = [], 0
    while i < len(c):
        j = i
        while j + 1 < len(c) and c[j + 1][2] == c[i][2]:
            j += 1
        if j - i + 1 >= loop:
            out.append([c[i][0], c[j][1], f'loop x{j - i + 1}'])
        if j + 1 < len(c) and c[j + 1][0] - c[j][1] >= hole:
            out.append([c[j][1], c[j + 1][0], 'hole'])
        i = j + 1
    out.sort()
    m = []
    for s in out:
        if m and s[0] - m[-1][1] < 20:
            m[-1][1] = max(m[-1][1], s[1]); m[-1][2] += ' + ' + s[2]
        else:
            m.append(s)
    return m


def splice(old, new):
    o, n = cues(old), cues(new)
    log = []
    for a, b, why in stretches(o):
        ins = [x for x in n if a <= (x[0] + x[1]) / 2 <= b]
        gone = [x for x in o if a <= (x[0] + x[1]) / 2 <= b]
        o = sorted([x for x in o if x not in gone] + (ins or gone[:1]))  # nothing heard there: keep the phrase once
        log.append((a, b, why, gone, ins))
    return o, log


def fmt(t):
    ms = round(t * 1000)
    return f'{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}'


def dump(c):
    return '\n'.join(f'{k}\n{fmt(a)} --> {fmt(b)}\n{t}\n' for k, (a, b, t) in enumerate(c, 1))


if __name__ == '__main__':
    old, new = (open(p, encoding='utf-8').read() for p in sys.argv[1:3])
    c, log = splice(old, new)
    for a, b, why, gone, ins in log:
        print(f'  {fmt(a)[:8]}-{fmt(b)[:8]} {why}: {len(gone)} cues -> {len(ins)} | OLD {gone[0][2][:50] if gone else ""} | NEW {" ".join(x[2] for x in ins)[:230]}')
    assert not [s for s in stretches(c) if 'loop' in s[2]], 'still loops'
    open(sys.argv[3], 'w', encoding='utf-8').write(dump(c))
    print('  words', sum(len(x[2].split()) for x in cues(old)), '->', sum(len(x[2].split()) for x in c))
