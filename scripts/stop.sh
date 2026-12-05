#!/usr/bin/env bash
# Stop all three app processes gracefully. App data is kept.
exec "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_ctl.sh" stop "$@"
