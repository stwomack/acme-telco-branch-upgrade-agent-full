#!/usr/bin/env bash
# Clear and reseed this demo's business data. Explains and changes nothing without --yes.
# Refuses while the app runs, while open demo cases exist, or when it cannot check either.
# Temporal history is never touched.
exec "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_ctl.sh" reset "$@"
