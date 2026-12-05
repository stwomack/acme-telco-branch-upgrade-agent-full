#!/usr/bin/env bash
# Run the unit, integration, browser and recovery tests against the presenter's
# Temporal Service. Every invocation gets its own data directory, ports, task
# queue and Workflow ID prefix, stops only the processes it started, and leaves
# any presenter case alone.
#
#   ./scripts/test.sh                 all tests in rehearsal mode
#   ./scripts/test.sh --live          also the live OpenAI tests (needs OPENAI_API_KEY)
#   ./scripts/test.sh tests/e2e -k a05   pass a selection through to pytest
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="$ROOT/.venv/bin/python"
if [[ ! -x "$PY" ]]; then
  echo "ERROR: $ROOT/.venv is missing. Run ./scripts/setup.sh first." >&2
  exit 1
fi

LIVE=0
ARGS=()
for arg in "$@"; do
  if [[ "$arg" == "--live" ]]; then LIVE=1; else ARGS+=("$arg"); fi
done

# Load .env for Temporal settings and, in live runs, the key. The environment wins.
if [[ -f "$ROOT/.env" ]]; then
  while IFS='=' read -r name value; do
    [[ -z "$name" || "$name" == \#* ]] && continue
    [[ -n "${!name:-}" ]] && continue
    [[ "$value" == your-* ]] && continue
    export "$name=$value"
  done < "$ROOT/.env"
fi

if [[ "$LIVE" == 1 ]]; then
  if [[ -z "${OPENAI_API_KEY:-}" ]]; then
    echo "ERROR: --live needs OPENAI_API_KEY in the environment or .env. No tests were run." >&2
    exit 2
  fi
  export LIVE_TESTS=1
else
  unset OPENAI_API_KEY
  unset LIVE_TESTS
fi

RUN_ID="$("$PY" -c 'import uuid; print(uuid.uuid4().hex[:8])')"
TEST_HOME="$(mktemp -d "${TMPDIR:-/tmp}/branch-upgrade-test.XXXXXX")"
read -r WEB_PORT TELECOM_API_PORT WORKER_STATUS_PORT < <("$PY" - <<'PY'
import socket
socks = [socket.socket() for _ in range(3)]
for s in socks:
    s.bind(("127.0.0.1", 0))
print(*[s.getsockname()[1] for s in socks])
for s in socks:
    s.close()
PY
)
export DATA_DIR="$TEST_HOME/data" WEB_PORT TELECOM_API_PORT WORKER_STATUS_PORT
export TASK_QUEUE="test-run-$RUN_ID" WORKFLOW_ID_PREFIX="test-run-$RUN_ID-"
unset DEMO_MODE APP_ENABLE_TEST_OPTIONS TELECOM_ENABLE_TEST_SWITCHES

cleanup() {
  # Stop any app process this run left behind, found only through this run's PID files.
  while IFS= read -r record; do
    DATA_DIR="$(dirname "$(dirname "$record")")" "$PY" "$ROOT/scripts/ctl.py" stop >/dev/null 2>&1 || true
  done < <(find "$TEST_HOME" -path '*/run/*.json' 2>/dev/null)
}
trap cleanup EXIT INT TERM

echo "test run $RUN_ID: task queue $TASK_QUEUE, Workflow ID prefix $WORKFLOW_ID_PREFIX"
echo "test data: $TEST_HOME"
if ! "$PY" "$ROOT/scripts/ctl.py" check-temporal; then
  echo "ERROR: tests need the presenter's Temporal Service. No tests were run." >&2
  exit 1
fi

cd "$ROOT"
[[ ${#ARGS[@]} -eq 0 ]] && ARGS=(tests)
"$ROOT/.venv/bin/pytest" -q -p no:cacheprovider --basetemp "$TEST_HOME/pytest" "${ARGS[@]}"
STATUS=$?
cleanup
if [[ "$STATUS" == 0 ]]; then
  rm -rf "$TEST_HOME"
  echo "test.sh: passed"
else
  echo "test.sh: FAILED (exit $STATUS). Logs and data kept in $TEST_HOME" >&2
fi
exit "$STATUS"
