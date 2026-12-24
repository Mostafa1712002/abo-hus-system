#!/bin/bash
# fetch.sh: finished work from the server to this PC, where the film line and the books look for it. Copying only, one connection.
# words.json is the film line's sign that a clip is ready, so it is unpacked last. Nothing is deleted on either side.
set -e; T=$(mktemp -d ~/.cache/abuhafs-fetch.XXXX); trap 'rm -rf "$T"' EXIT
ssh -o ConnectTimeout=20 root@7erfa-system.com 'cd /var/lib/abuhafsjobs && { find lessons/heard bukhari-short/out -type f; for w in $(find hadith/clips -name words.json); do d=${w%/*}; for f in clip.json review.json heard.json hear.json voice.wav words.json; do [ -f $d/$f ] && echo $d/$f; done; done; find hadith/clips -name reject.txt; } | tar czf - -T -' | tar xzf - -C "$T"
L=${LINE:-$HOME/.cache/abuhafs-hadith/line}/clips
rsync -a "$T/lessons/heard/" ~/.cache/abuhafs-srt/heard/
rsync -a "$T/bukhari-short/out/" /mnt/hdd/abuhafs-redo/out/
if [ -d "$T/hadith/clips" ]; then rsync -a --exclude=words.json "$T/hadith/clips/" "$L/"; rsync -a "$T/hadith/clips/" "$L/"; fi
echo "lessons $(ls "$T/lessons/heard" | grep -c srt), bukhari $(ls "$T/bukhari-short/out" | grep -c srt), hadith clips ready $(find "$T/hadith" -name words.json 2>/dev/null | wc -l), refused $(find "$T/hadith" -name reject.txt 2>/dev/null | wc -l)"
