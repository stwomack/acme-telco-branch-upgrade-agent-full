#!/usr/bin/env bash
# Shared wrapper: run scripts/ctl.py with the project virtual environment.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [[ ! -x "$ROOT/.venv/bin/python" ]]; then
  echo "ERROR: $ROOT/.venv is missing. Run ./scripts/setup.sh first." >&2
  exit 1
fi
exec "$ROOT/.venv/bin/python" "$ROOT/scripts/ctl.py" "$@"
