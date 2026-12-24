#!/bin/bash
# ends when YouTube refuses three pairs in a row; systemd starts it again after half an hour and it goes on from heard/
export LESSONS_DIR=$HOME/lessons NO_APPLY=1 ASR_VAD=1
exec /opt/abuhafs/jobs/venv/bin/python -u /opt/abuhafs/jobs/lessons/lessons.py
