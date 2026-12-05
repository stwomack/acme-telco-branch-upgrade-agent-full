#!/usr/bin/env bash
# Regenerate requirements.lock from requirements.in with pinned hashes. Needs uv.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
command -v uv >/dev/null 2>&1 || { echo "lock.sh: uv is required to regenerate the lock file (https://docs.astral.sh/uv/)" >&2; exit 1; }
uv pip compile "$ROOT/requirements.in" --generate-hashes --python-version 3.11 --universal \
  --no-header -o "$ROOT/requirements.lock"
echo "lock.sh: wrote $ROOT/requirements.lock"
