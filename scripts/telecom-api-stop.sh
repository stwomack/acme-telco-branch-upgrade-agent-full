#!/usr/bin/env bash
# Stop the fictional telecom API.
exec "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_ctl.sh" telecom-api-stop "$@"
