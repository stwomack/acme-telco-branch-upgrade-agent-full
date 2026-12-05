#!/usr/bin/env bash
# Start the telecom API, agent Worker and web app. Default and --live: Live OpenAI. --rehearsal: scripted model.
exec "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_ctl.sh" start "$@"
