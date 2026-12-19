#!/bin/sh
# A single run of ikea_okazje.py in WSL, called from the Windows Task
# Scheduler via wsl.exe (docs/advanced.md, section "WSL"). Uses the same
# flock lock as cron and systemd, and appends stdout and stderr to a log.
#
# Variables you can override (optional):
#   IKEA_OKAZJE_PYTHON - interpreter; default: .venv in the repo, and
#                        without it /usr/bin/python3
#   IKEA_OKAZJE_LOCK   - lock file; default: ~/.ikea_okazje.lock
#   IKEA_OKAZJE_LOG    - log file; default: ~/ikea_okazje.log
set -eu

REPO_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
LOCK_FILE=${IKEA_OKAZJE_LOCK:-$HOME/.ikea_okazje.lock}
LOG_FILE=${IKEA_OKAZJE_LOG:-$HOME/ikea_okazje.log}

if [ -n "${IKEA_OKAZJE_PYTHON:-}" ]; then
    PYTHON=$IKEA_OKAZJE_PYTHON
elif [ -x "$REPO_DIR/.venv/bin/python" ]; then
    PYTHON=$REPO_DIR/.venv/bin/python
else
    PYTHON=/usr/bin/python3
fi

export PYTHONUNBUFFERED=1
exec /usr/bin/flock -n "$LOCK_FILE" "$PYTHON" "$REPO_DIR/ikea_okazje.py" >>"$LOG_FILE" 2>&1
