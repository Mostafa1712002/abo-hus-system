#!/bin/bash
# hadith clips: fetch and hear, review, cut twenty, settle the doubtful words; again until nothing is left. No drawing, no rendering.
export SHORTS_DIR=$HOME/hadith QURAN_XML=/opt/abuhafs/jobs/hadith/quran-uthmani.xml HF_HOME=/opt/abuhafs/jobs/hf HF_HUB_OFFLINE=1
export NO_USAGE=1 CUT_BATCH=1 MALLOC_ARENA_MAX=1 CUT_FREE_MB=1500 CUT_WAITING=100000
mkdir -p "$SHORTS_DIR"/{lect,aud,clips,out}
# venv-align (torch + the aligner, same versions as the PC) belongs to the uploader and is only read here
f(){ "$@" || { echo "$(date '+%F %T') stopped: ${*: -2}"; bad=1; }; }
P="/opt/abuhafs/youtube-auto-uploader/venv-align/bin/python -u /opt/abuhafs/jobs/hadith/src/factory/factory.py"
while :; do
  if [ -z "$(find "$SHORTS_DIR/listened" -mmin -180 2>/dev/null)" ]; then touch "$SHORTS_DIR/listened"; f $P listen 40; fi      # YouTube is asked at most every three hours
  bad=      # its refusal does not hold up the clips that are already here
  f $P review
  f flock "$SHARE/heavy.lock" $P cut 20
  f $P hear
  if [ -z "$bad" ] && compgen -G "$SHORTS_DIR/clips/*/win.wav" >/dev/null; then sleep 30; else sleep 3h; fi
done
