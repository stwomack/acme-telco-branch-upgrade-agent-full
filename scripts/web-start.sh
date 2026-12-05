#!/usr/bin/env bash
# Start the presenter web app.
exec "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_ctl.sh" web-start "$@"
