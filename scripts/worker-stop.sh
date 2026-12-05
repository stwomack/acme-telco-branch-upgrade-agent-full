#!/usr/bin/env bash
# Stop the agent Worker gracefully.
exec "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_ctl.sh" worker-stop "$@"
