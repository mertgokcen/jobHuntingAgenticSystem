#!/bin/zsh
# Start the job-hunting assistant from anywhere: ./jobhunt.sh  (extra args are passed through)
cd "$(dirname "$0")" || exit 1
exec .venv/bin/python -m jobhunt "$@"
