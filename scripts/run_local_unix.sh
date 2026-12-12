#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PYTHON_BIN="${PYTHON_BIN:-python3}"
"$PYTHON_BIN" -c 'import sys; assert sys.version_info >= (3, 10), "Python 3.10 or newer is required"'

if [[ ! -x .venv-local/bin/python ]]; then
  "$PYTHON_BIN" -m venv .venv-local
fi
.venv-local/bin/python -m pip install --upgrade pip
.venv-local/bin/python -m pip install -r requirements-local.txt
exec .venv-local/bin/python local_app.py
