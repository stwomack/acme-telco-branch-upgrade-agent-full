#!/usr/bin/env bash
# One-time setup: project-local .venv, locked dependencies, Playwright Chromium.
# Safe to run more than once. Works from any directory.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="$ROOT/.venv"
LOCK="$ROOT/requirements.lock"
STAMP="$VENV/.requirements.lock.sha256"

fail() { echo "setup.sh: ERROR: $*" >&2; exit 1; }
info() { echo "setup.sh: $*"; }

py_ok() {
  "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1
}

find_python() {
  if [[ -n "${PYTHON:-}" ]]; then
    command -v "$PYTHON" >/dev/null 2>&1 || fail "PYTHON=$PYTHON was not found on PATH."
    py_ok "$PYTHON" || fail "PYTHON=$PYTHON is older than Python 3.11. temporalio-openai-agents requires 3.11 or later."
    echo "$PYTHON"; return
  fi
  local candidate
  for candidate in python3.13 python3.12 python3.11 python3.14 python3; do
    if command -v "$candidate" >/dev/null 2>&1 && py_ok "$candidate"; then
      echo "$candidate"; return
    fi
  done
  fail "Python 3.11 or later was not found. Install it (for example 'brew install python@3.13' on macOS or your distribution's python3.13 package on Linux), or set PYTHON to its path, then rerun ./scripts/setup.sh."
}

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1
  else shasum -a 256 "$1" | cut -d' ' -f1; fi
}

[[ -f "$LOCK" ]] || fail "missing $LOCK. Restore it from git or run ./scripts/lock.sh."

if [[ -x "$VENV/bin/python" ]] && ! py_ok "$VENV/bin/python"; then
  info "existing .venv is unusable or older than Python 3.11, recreating it"
  rm -rf "$VENV"
fi

if [[ ! -x "$VENV/bin/python" ]]; then
  PY="$(find_python)"
  info "creating .venv with $PY ($("$PY" --version 2>&1))"
  "$PY" -m venv "$VENV" || fail "'$PY -m venv' failed. On Debian or Ubuntu install the python3-venv package for that Python version."
fi

LOCK_SHA="$(sha256_of "$LOCK")"
if [[ -f "$STAMP" && "$(cat "$STAMP")" == "$LOCK_SHA" ]]; then
  info "locked dependencies already installed ($("$VENV/bin/python" --version))"
else
  info "installing locked dependencies into .venv"
  "$VENV/bin/python" -m pip install --quiet --disable-pip-version-check --upgrade pip \
    || fail "could not upgrade pip. Check network access to pypi.org."
  "$VENV/bin/python" -m pip install --quiet --disable-pip-version-check --require-hashes -r "$LOCK" \
    || fail "dependency install failed. Check network access to pypi.org and the output above."
  echo "$LOCK_SHA" > "$STAMP"
fi

info "provisioning the Playwright Chromium browser"
"$VENV/bin/python" -m playwright install chromium >/dev/null \
  || fail "Playwright browser download failed. Check network access, then rerun ./scripts/setup.sh. On Linux you may also need '$VENV/bin/python -m playwright install-deps chromium'."

"$VENV/bin/python" - <<'PY' || fail "installed packages failed to import"
import importlib.metadata as md
import temporalio.openai_agents  # noqa: F401
import agents  # noqa: F401
for name in ("temporalio", "temporalio-openai-agents", "openai-agents", "openai"):
    print(f"setup.sh:   {name} {md.version(name)}")
PY

[[ -f "$ROOT/.env" ]] || info "optional: copy .env.example to .env and fill in OPENAI_API_KEY for live mode"
info "done. Python: $("$VENV/bin/python" --version). Next: make up (live) or make rehearsal."
