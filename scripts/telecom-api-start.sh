#!/usr/bin/env bash
# Start the fictional telecom API.
exec "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_ctl.sh" telecom-api-start "$@"
