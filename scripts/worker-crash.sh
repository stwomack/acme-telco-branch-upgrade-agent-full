#!/usr/bin/env bash
# Use at the Awaiting approval screen: SIGKILL the verified agent Worker, confirm it is down, print the restart command.
exec "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_ctl.sh" worker-crash "$@"
