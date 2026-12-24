#!/bin/bash
# The live sites come first. Under 1.5 GB available: all the jobs are frozen where they stand; from 2 GB they go on.
# A frozen job keeps its memory, so after ten minutes, or at once under 700 MB, the two big ones are stopped and
# started again when 3.5 GB are free. They resume from their files. LOW=/OK=/BACK= (MB) are for a test.
LOW=${LOW:-1500} OK=${OK:-2000} BACK=${BACK:-3500} BIG="abuhafs-lessons abuhafs-hadith"
av(){ awk '/^MemAvailable/{print int($2/1024)}' /proc/meminfo; }
frozen= ; stopped= ; n=0; systemctl thaw abuhafsjobs.slice 2>/dev/null      # a guard that died may have left them frozen
trap 'systemctl thaw abuhafsjobs.slice' EXIT
while sleep 5; do
  a=$(av)
  if [ "$a" -lt $LOW ]; then
    [ -z "$frozen" ] && systemctl freeze abuhafsjobs.slice && frozen=1 n=0 && echo "paused, $a MB available"
    n=$((n+1))
    if [ -z "$stopped" ] && { [ $n -ge 120 ] || [ "$a" -lt 700 ]; }; then
      for j in $BIG; do systemctl -q is-active $j && stopped="$stopped $j"; done
      systemctl thaw abuhafsjobs.slice; frozen=
      [ -n "$stopped" ] && systemctl stop $stopped && echo "stopped$stopped, $a MB available"
    fi
  elif [ -n "$frozen" ] && [ "$a" -ge $OK ]; then systemctl thaw abuhafsjobs.slice && frozen= && echo "went on, $a MB available"
  elif [ -n "$stopped" ] && [ "$a" -ge $BACK ]; then systemctl start $stopped && echo "started again$stopped, $a MB available" && stopped=
  fi
done
