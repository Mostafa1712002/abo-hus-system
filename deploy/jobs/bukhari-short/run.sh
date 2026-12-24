#!/bin/bash
# The second commentary: lessons without a usable transcript, one after the other, Groq free limit, files only (out/<id>.srt)
export REDO_DIR=$HOME/bukhari-short; cd "$REDO_DIR" || exit 1; mkdir -p out audio pieces; n=0
GROQ_API_KEY=$(<"$CREDENTIALS_DIRECTORY/groq"); export GROQ_API_KEY
while read -r x; do
  [ -s "out/${x%%:*}.srt" ] && continue
  /opt/abuhafs/jobs/venv/bin/python -u /opt/abuhafs/jobs/bukhari-short/redo_short_pieces.py "$x" </dev/null || { echo "failed $x"; n=$((n+1)); [ $n -ge 2 ] && { echo "two failures, stopped"; exit 1; }; }
done < short-list.txt
[ $n = 0 ] && echo "all done"; exit $n
