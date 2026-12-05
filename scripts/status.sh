#!/usr/bin/env bash
# Show process state, URLs, Temporal connectivity, mode, Worker availability and active cases.
exec "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_ctl.sh" status "$@"
