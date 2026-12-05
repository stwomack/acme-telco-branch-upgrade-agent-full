#!/usr/bin/env bash
# Fail on em dashes, en dashes and emoji in shipped files, and on any name listed
# in a local, gitignored .style-denylist (one per line).
#   exit 0  every required path was scanned and is clean
#   exit 1  at least one hit (file and line printed)
#   exit 2  a required path is missing
# Builder inputs (BUILD-BRIEF.md, BRIEF-CHANGES.md, CLAUDE.md, PROMPT.md, prd.json,
# progress.txt) are never scanned.
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="$(command -v python3 || true)"
[[ -x "$ROOT/.venv/bin/python" ]] && PY="$ROOT/.venv/bin/python"
if [[ -z "$PY" ]]; then
  echo "ERROR: python3 is required" >&2
  exit 2
fi
exec "$PY" - "$ROOT" <<'PYCODE'
import re
import sys
from pathlib import Path

root = Path(sys.argv[1])
REQUIRED = ["README.md", "RUNBOOK.md", "TALK_TRACK.md", "CONTRACT.md", "Makefile",
            "app", "worker", "services", "shared", "scripts", "tests"]
OPTIONAL = ["VERIFICATION-REPORT.md"]
NEVER = {"BUILD-BRIEF.md", "BRIEF-CHANGES.md", "CLAUDE.md", "PROMPT.md", "prd.json", "progress.txt"}
SKIP_DIRS = {"__pycache__", ".pytest_cache", "node_modules"}

DASHES = re.compile("[\u2013\u2014]|&[mn]dash;|&#821[12];|&#x201[34];", re.IGNORECASE)
EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\U0001F1E6-\U0001F1FF\u2600-\u27bf\u2b00-\u2bff\u2300-\u23ff"
    "\u3030\u303d\u3297\u3299\ufe0f\u200d\u20e3]"
)

missing = [p for p in REQUIRED if not (root / p).exists()]
if missing:
    for p in missing:
        print(f"check-style: required path missing: {p}", file=sys.stderr)
    sys.exit(2)

deny: list[str] = []
deny_file = root / ".style-denylist"
if deny_file.exists():
    for line in deny_file.read_text(encoding="utf-8").splitlines():
        name = line.strip()
        if name and not name.startswith("#"):
            deny.append(name)
deny_patterns = [(i + 1, re.compile(re.escape(n), re.IGNORECASE)) for i, n in enumerate(deny)]


def files():
    for p in REQUIRED + [o for o in OPTIONAL if (root / o).exists()]:
        path = root / p
        if path.is_file():
            yield path
            continue
        for f in sorted(path.rglob("*")):
            if f.is_file() and not (set(f.relative_to(root).parts) & SKIP_DIRS) and f.name not in NEVER:
                yield f


hits = 0
scanned = 0
for f in files():
    data = f.read_bytes()
    if b"\0" in data[:8192]:
        continue  # binary, such as the logo image
    text = data.decode("utf-8", errors="replace")
    scanned += 1
    rel = f.relative_to(root)
    for n, line in enumerate(text.splitlines(), 1):
        if DASHES.search(line):
            print(f"{rel}:{n}: em or en dash")
            hits += 1
        if EMOJI.search(line):
            print(f"{rel}:{n}: emoji or pictograph U+{ord(EMOJI.search(line).group()):04X}")
            hits += 1
        for entry, pat in deny_patterns:
            if pat.search(line):
                print(f"{rel}:{n}: name from .style-denylist (entry {entry})")
                hits += 1

if hits:
    print(f"check-style: {hits} problem(s) in {scanned} files", file=sys.stderr)
    sys.exit(1)
extra = f", {len(deny)} denylist name(s)" if deny else ""
print(f"check-style: clean, {scanned} files scanned{extra}")
PYCODE
