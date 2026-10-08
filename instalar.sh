#!/usr/bin/env bash
# Instalación en un solo paso: ./instalar.sh
set -euo pipefail
cd "$(dirname "$0")"

PYTHON=""
for candidate in python3.13 python3.12 python3; do
  if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)'; then
    PYTHON="$candidate"; break
  fi
done
if [ -z "$PYTHON" ]; then
  echo "Se necesita Python 3.12 o superior. En Mac: brew install python@3.13"
  exit 1
fi

echo "Usando $($PYTHON --version)"
[ -d .venv ] || "$PYTHON" -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -e '.[dev]'
echo "Instalación completa."
echo

./meli setup
