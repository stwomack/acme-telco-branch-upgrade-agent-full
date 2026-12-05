#!/usr/bin/env bash
# Stop the presenter web app.
exec "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_ctl.sh" web-stop "$@"
