#!/usr/bin/env bash
# Start the agent Worker with the persisted mode and task queue.
exec "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_ctl.sh" worker-start "$@"
