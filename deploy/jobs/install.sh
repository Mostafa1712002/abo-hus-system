#!/bin/bash
# install.sh: run on the server from /opt/abuhafs/jobs after the code is copied there. Can be run again; enables nothing.
set -e; J=/opt/abuhafs/jobs; H=/var/lib/abuhafsjobs; cd $J; low="nice -n 19 ionice -c3"
chmod 755 $J      # other jobs of ours may live beside these three (films/): their files are not touched
systemd-run -q --wait --collect -p DynamicUser=yes -p User=abuhafsjobs -p StateDirectory=abuhafsjobs /bin/true
[ -d $J/state ] && { for d in $J/state/* $J/state/.cache; do cp -a $d $H/; done; rm -rf $J/state; }
mkdir -p $H/.cache/abuhafs-srt/yt/bin $H/.venvs $H/inbox
mkdir -p $H/lessons/yt/bin; ln -sfn $J/bin/yt-dlp $H/lessons/yt/bin/yt-dlp; ln -sfn $J/bin/yt-dlp $H/.cache/abuhafs-srt/yt/bin/yt-dlp; ln -sfn $J/deepfilter $H/.venvs/deepfilter
chown -hR --reference=$H/. $H/
[ -x venv/bin/yt-dlp ] || { python3 -m venv venv; $low venv/bin/pip -q --no-cache-dir install 'yt-dlp[default]==2026.12.12' requests uv; }
[ -x deepfilter/bin/deepFilter ] || { export UV_PYTHON_INSTALL_DIR=$J/python UV_CACHE_DIR=$J/uvcache
  venv/bin/uv -q venv --python 3.11 deepfilter
  $low venv/bin/uv -q pip install -p deepfilter/bin/python --extra-index-url https://download.pytorch.org/whl/cpu --index-strategy unsafe-best-match -r deepfilter.txt; rm -rf uvcache; }
M=models--MahmoudAshraf--mms-300m-1130-forced-aligner
[ -d hf/hub/$M ] || { m=$(find /opt/abuhafs /root -type d -name $M -not -path '*/.locks/*' 2>/dev/null | head -1); [ -n "$m" ] && mkdir -p hf/hub && $low cp -a "$m" hf/hub/ && chmod -R a+rX hf; echo "aligner model from: ${m:-NOT FOUND}"; }
cp units/* /etc/systemd/system/; systemctl daemon-reload
