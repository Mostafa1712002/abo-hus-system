"""Fill empty transcripts of whole site categories from whisper.markoum.com.

Usage: collect_srt.py CATEGORY_ID [CATEGORY_ID ...]   (cron, every 30 min)

The service queues a video on the first call and returns the SRT on a later one.
Transcripts with a long repeated loop or a long hole are not saved to the site;
they are listed as BAD for a manual re-transcription.
"""
import re
import subprocess
import sys
import time

from srt_prefetch import CACHE, whisper

MYSQL = ["mysql", "--defaults-file=/root/.my.cnf", "--default-character-set=utf8mb4", "abuhafs_info"]
ASK = 12  # new requests per run


def seconds(t):
    h, m, s = t.replace(",", ".").split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def problem(srt):
    cues = re.findall(r"([\d:]+[,.]\d+) --> ([\d:]+[,.]\d+)[^\n]*\n(.*?)(?=\n\s*\n|\Z)", srt, re.S)
    if len(cues) < 20:
        return "too few cues"
    texts = [" ".join(c[2].split()) for c in cues]
    run = longest = 1
    for a, b in zip(texts, texts[1:]):
        run = run + 1 if a == b else 1
        longest = max(longest, run)
    if longest > 8:
        return f"loop x{longest}"
    gap = max(seconds(b[0]) - seconds(a[1]) for a, b in zip(cues, cues[1:]))
    if gap > 180:
        return f"hole {gap:.0f}s"
    words = sum(len(t.split()) for t in texts)
    if words / (seconds(cues[-1][1]) / 60) < 40:
        return "too few words"
    return ""


def save(video_id, srt):
    data = srt.encode("utf-8").hex()
    sql = (f"UPDATE videos SET subtitle_srt=CONVERT(UNHEX('{data}') USING utf8mb4), has_subtitle=1, "
           f"subtitle_generated_at=NOW() WHERE id={int(video_id)} AND IFNULL(subtitle_srt,'')='';")
    subprocess.run(MYSQL, input=sql, text=True, check=True)


def main(categories):
    cats = ",".join(str(int(c)) for c in categories)
    rows = subprocess.run(
        MYSQL + ["-N", "-e", "SELECT id, video_id FROM videos WHERE deleted_at IS NULL AND IFNULL(subtitle_srt,'')='' "
                 f"AND category_id IN ({cats}) ORDER BY FIELD(category_id,{cats}), id DESC"],
        capture_output=True, text=True, check=True).stdout.split("\n")
    count = {"saved": 0, "bad": 0, "waiting": 0}
    for row in filter(None, rows):
        site_id, yt = row.split("\t")
        cache = CACHE / f"{yt}.srt"
        srt = cache.read_text(encoding="utf-8", errors="replace") if cache.exists() else ""
        if "-->" not in srt:
            if count["waiting"] >= ASK:
                continue
            try:
                srt, info = whisper(yt)
            except Exception as e:
                srt, info = "", f"error {e}"
            if not srt:
                count["waiting"] += 1
                print(site_id, yt, info)
                continue
            cache.write_text(srt, encoding="utf-8")
        bad = problem(srt)
        if bad:
            count["bad"] += 1
            print(site_id, yt, "BAD", bad)
        else:
            save(site_id, srt)
            count["saved"] += 1
    print(time.strftime("%F %T"), count)


if __name__ == "__main__":
    good = "\n\n".join(f"{i}\n00:{i:02d}:00,000 --> 00:{i:02d}:59,000\n" + f"كلمة{i} " * 60 for i in range(30))
    assert problem(good) == ""
    assert problem(re.sub(r"كلمة\d+", "كلمة", good)).startswith("loop")
    assert problem("\n\n".join(b for i, b in enumerate(good.split("\n\n")) if not 5 < i < 11)).startswith("hole")
    if len(sys.argv) > 1:
        main(sys.argv[1:])
