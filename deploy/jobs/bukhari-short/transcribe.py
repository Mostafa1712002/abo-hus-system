#!/usr/bin/env python3
"""
Transcribe audio/video to text + SRT using Groq's whisper-large-v3.

- Reads the API key from ~/.config/groq/key (or the GROQ_API_KEY env var).
- Normalizes any input (audio or video) to 16 kHz mono mp3 via ffmpeg.
- Splits long inputs into chunks so every request stays under Groq's
  25 MB free-tier limit, then stitches text + timestamps back together.
- Writes <stem>.txt and/or <stem>.srt next to the source file.

Usage:
    transcribe.py INPUT [--lang ar] [--turbo] [--formats txt,srt]
                  [--out DIR] [--chunk-seconds 600] [--prompt "..."]
"""

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import requests

GROQ_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
KEY_FILE = Path.home() / ".config" / "groq" / "key"


def die(msg, code=1):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(code)


def load_key():
    env = os.environ.get("GROQ_API_KEY")
    if env:
        return env.strip()
    if KEY_FILE.exists():
        key = KEY_FILE.read_text().strip()
        if key:
            return key
    die(f"No Groq API key. Set GROQ_API_KEY or write it to {KEY_FILE}")


def run(cmd):
    """Run a command, return stdout, raise on failure."""
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        die(f"command failed: {' '.join(cmd)}\n{p.stderr.strip()}")
    return p.stdout.strip()


def probe_duration(path):
    out = run([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(path),
    ])
    try:
        return float(out)
    except ValueError:
        die(f"could not read duration of {path}")


def normalize_audio(src, workdir):
    """Re-encode to 16 kHz mono mp3 (small, Groq-friendly)."""
    out = Path(workdir) / "audio.mp3"
    run([
        "ffmpeg", "-y", "-i", str(src),
        "-vn", "-ar", "16000", "-ac", "1", "-b:a", "64k",
        str(out), "-loglevel", "error",
    ])
    return out


def split_chunks(audio, workdir, chunk_seconds):
    """Split into fixed-length chunks; drop tiny tail segments Groq would reject."""
    pattern = str(Path(workdir) / "chunk_%04d.mp3")
    run([
        "ffmpeg", "-y", "-i", str(audio),
        "-f", "segment", "-segment_time", str(chunk_seconds),
        "-c", "copy", pattern, "-loglevel", "error",
    ])
    chunks = []
    for c in sorted(Path(workdir).glob("chunk_*.mp3")):
        dur = probe_duration(c)
        if dur >= 0.2:  # skip sub-0.2s tail (Groq min is 0.01s)
            chunks.append((c, dur))
    return chunks


def transcribe_chunk(path, key, model, lang, prompt):
    data = [
        ("model", model),
        ("response_format", "verbose_json"),
        ("timestamp_granularities[]", "segment"),
    ]
    if lang:
        data.append(("language", lang))
    if prompt:
        data.append(("prompt", prompt))

    last_err = None
    for attempt in range(3):
        try:
            with open(path, "rb") as fh:
                r = requests.post(
                    GROQ_URL,
                    headers={"Authorization": f"Bearer {key}"},
                    files={"file": (path.name, fh, "audio/mpeg")},
                    data=data,
                    timeout=300,
                )
            if r.status_code == 200:
                return r.json()
            if r.status_code == 429:  # rate limited, back off
                import time
                time.sleep(5 * (attempt + 1))
                last_err = f"429 {r.text[:200]}"
                continue
            die(f"Groq {r.status_code}: {r.text[:500]}")
        except requests.RequestException as e:
            last_err = str(e)
            import time
            time.sleep(3 * (attempt + 1))
    die(f"failed after retries: {last_err}")


def fmt_ts(seconds):
    if seconds < 0:
        seconds = 0
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def build_srt(segments):
    lines = []
    for i, seg in enumerate(segments, 1):
        text = seg["text"].strip()
        lines.append(str(i))
        lines.append(f"{fmt_ts(seg['start'])} --> {fmt_ts(seg['end'])}")
        lines.append(text)
        lines.append("")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description="Transcribe audio/video via Groq whisper-large-v3")
    ap.add_argument("input", help="audio or video file path")
    ap.add_argument("--lang", default=None, help="force language code, e.g. ar (default: auto-detect)")
    ap.add_argument("--model", default="whisper-large-v3", help="Groq model")
    ap.add_argument("--turbo", action="store_true", help="use whisper-large-v3-turbo (faster/cheaper)")
    ap.add_argument("--formats", default="txt,srt", help="comma list: txt,srt")
    ap.add_argument("--out", default=None, help="output directory (default: same as input)")
    ap.add_argument("--chunk-seconds", type=int, default=600, help="chunk length in seconds")
    ap.add_argument("--prompt", default=None, help="optional context/spelling hint for whisper")
    args = ap.parse_args()

    src = Path(args.input).expanduser()
    if not src.exists():
        die(f"file not found: {src}")

    key = load_key()
    model = "whisper-large-v3-turbo" if args.turbo else args.model
    formats = {f.strip() for f in args.formats.split(",") if f.strip()}
    out_dir = Path(args.out).expanduser() if args.out else src.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = src.stem

    duration = probe_duration(src)
    print(f"[transcribe] {src.name} | {duration/60:.1f} min | model={model} | lang={args.lang or 'auto'}")

    with tempfile.TemporaryDirectory(prefix="transcribe_") as workdir:
        audio = normalize_audio(src, workdir)
        size_mb = audio.stat().st_size / 1e6

        if size_mb > 24 or duration > args.chunk_seconds:
            chunks = split_chunks(audio, workdir, args.chunk_seconds)
        else:
            chunks = [(audio, duration)]
        print(f"[transcribe] normalized audio {size_mb:.1f} MB -> {len(chunks)} chunk(s)")

        full_text_parts = []
        all_segments = []
        detected_lang = None
        offset = 0.0
        for idx, (chunk, chunk_dur) in enumerate(chunks):
            print(f"[transcribe] chunk {idx+1}/{len(chunks)} ...", flush=True)
            res = transcribe_chunk(chunk, key, model, args.lang, args.prompt)
            detected_lang = detected_lang or res.get("language")
            full_text_parts.append((res.get("text") or "").strip())
            for seg in res.get("segments", []) or []:
                all_segments.append({
                    "start": seg["start"] + offset,
                    "end": seg["end"] + offset,
                    "text": seg["text"],
                })
            offset += chunk_dur

        full_text = "\n".join(p for p in full_text_parts if p).strip()

        written = []
        if "txt" in formats:
            txt_path = out_dir / f"{stem}.txt"
            txt_path.write_text(full_text + "\n", encoding="utf-8")
            written.append(txt_path)
        if "srt" in formats:
            srt_path = out_dir / f"{stem}.srt"
            srt_path.write_text(build_srt(all_segments), encoding="utf-8")
            written.append(srt_path)

    print(f"[transcribe] done | detected language: {detected_lang} | {len(full_text)} chars")
    for w in written:
        print(f"[transcribe] wrote: {w}")
    preview = full_text[:300].replace("\n", " ")
    print(f"[transcribe] preview: {preview}{'...' if len(full_text) > 300 else ''}")


if __name__ == "__main__":
    main()
