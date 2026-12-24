#!/bin/bash
# install.sh: run on the server from /opt/abuhafs/jobs after the code is copied there. Can be run again; enables nothing.
set -e; J=/opt/abuhafs/jobs; H=/var/lib/abuhafsjobs; cd $J; low="nice -n 19 ionice -c3"
chmod 755 $J      # other jobs of ours may live beside these three (films/): their files are not touched
# two users: the hadith job holds the Claude token, so nothing else runs as its user. They share only $I: the inbox and two marks.
I=/var/lib/abuhafsshare; W=/var/lib/abuhafshadith; groupadd -rf abuhafsshare
install -d -o root -g abuhafsshare -m 2750 $I $I/inbox
for f in heavy.lock youtube-refused; do [ -e $I/$f ] || { touch -d 2000-01-01 $I/$f; chgrp abuhafsshare $I/$f; chmod 660 $I/$f; }; done
for u in abuhafsjobs abuhafshadith; do systemd-run -q --wait --collect -p DynamicUser=yes -p User=$u -p StateDirectory=$u -p StateDirectoryMode=0700 /bin/true; done
# state/ = what was copied from the PC, once
[ -d $J/state ] && { mv $J/state/hadith $J/state/.cache $W/; mv $J/state/lessons $J/state/bukhari-short $H/; rm -rf $J/state; }
mkdir -p $H/lessons/yt/bin $H/.cache/abuhafs-srt/yt/bin $W/.cache/abuhafs-srt/yt/bin $W/.venvs $W/claude
for d in $H/lessons $H/.cache/abuhafs-srt $W/.cache/abuhafs-srt; do ln -sfn $J/bin/yt-dlp $d/yt/bin/yt-dlp; done; ln -sfn $J/deepfilter $W/.venvs/deepfilter
for h in $H $W; do chown -hR --reference=$h/. $h/; done
[ -x venv/bin/yt-dlp ] || { python3 -m venv venv; $low venv/bin/pip -q --no-cache-dir install 'yt-dlp[default]==2026.12.12' requests uv; }
[ -x deepfilter/bin/deepFilter ] || { export UV_PYTHON_INSTALL_DIR=$J/python UV_CACHE_DIR=$J/uvcache
  venv/bin/uv -q venv --python 3.11 deepfilter
  $low venv/bin/uv -q pip install -p deepfilter/bin/python --extra-index-url https://download.pytorch.org/whl/cpu --index-strategy unsafe-best-match -r deepfilter.txt; rm -rf uvcache; }
M=models--MahmoudAshraf--mms-300m-1130-forced-aligner
REV=49402e9577b1158620820667c218cd494cc44486; [ -s hf/hub/$M/snapshots/$REV/model.safetensors ] || { HF_HOME=$J/hf $low /opt/abuhafs/youtube-auto-uploader/venv-align/bin/python -B -c "from huggingface_hub import snapshot_download as s; s('MahmoudAshraf/mms-300m-1130-forced-aligner', revision='$REV', allow_patterns=['*.json', 'model.safetensors'])"
  mkdir -p hf/hub/$M/refs; echo -n $REV > hf/hub/$M/refs/main; chmod -R a+rX hf; }
cp units/* /etc/systemd/system/; systemctl daemon-reload
