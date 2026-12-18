#!/bin/sh
# Jedno uruchomienie ikea_okazje.py w WSL, wywolywane z Harmonogramu zadan
# Windows przez wsl.exe (docs/zaawansowane.md, sekcja "WSL"). Uzywa tej
# samej blokady flock co cron i systemd, a stdout i stderr dopisuje do logu.
#
# Zmienne do nadpisania (opcjonalnie):
#   IKEA_OKAZJE_PYTHON - interpreter; domyslnie .venv z repo, a bez niego
#                        /usr/bin/python3
#   IKEA_OKAZJE_LOCK   - plik blokady; domyslnie ~/.ikea_okazje.lock
#   IKEA_OKAZJE_LOG    - plik logu; domyslnie ~/ikea_okazje.log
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
