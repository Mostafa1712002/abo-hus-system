#!/bin/bash
# fetch.sh: finished work from the server to this PC, where the film line and the books look for it. Copying only, one connection.
# There it is packed by the jobs' own users, never by root; here fetch_unpack.py takes only plain files with the names we know.
set -e -o pipefail; here=$(dirname "$(readlink -f "$0")"); T=$(mktemp -d ~/.cache/abuhafs-fetch.XXXX); trap 'rm -rf "$T"' EXIT
ssh -o ConnectTimeout=20 root@7erfa-system.com bash <<'R' | python3 -I "$here/fetch_unpack.py" "$T"
pack(){ u=$1; shift; systemd-run -q --pipe --wait --collect -p DynamicUser=yes -p User=$u -p StateDirectory=$u -p ProtectSystem=strict -p Nice=19 -p WorkingDirectory=/var/lib/$u -E LC_ALL=C /bin/bash -o pipefail -c "find $* -type f -regextype posix-extended -regex '.*/([A-Za-z0-9_-]{1,64}\.(srt|bad)|(clip|review|heard|hear|words)\.json|voice\.wav|reject\.txt)' -print0 | tar cf - --null --verbatim-files-from -T -" </dev/null; }
set -e; pack abuhafsjobs lessons/heard bukhari-short/out; pack abuhafshadith hadith/clips
R
python3 -I "$here/fetch_unpack.py" --place "$T" ~/.cache/abuhafs-srt/heard /mnt/hdd/abuhafs-redo/out "${LINE:-$HOME/.cache/abuhafs-hadith/line}/clips"
