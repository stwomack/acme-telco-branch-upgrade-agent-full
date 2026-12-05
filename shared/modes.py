"""Execution mode (live OpenAI or scripted rehearsal) and model resolution.

The mode is persisted under the data directory by start.sh so a Worker
restarted after a crash uses the same provider. The web app resolves the model
name here, outside Workflow code, and passes it in the Workflow input so an
open case keeps its model.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path

MODE_LIVE = "live"
MODE_REHEARSAL = "rehearsal"
MODES = (MODE_LIVE, MODE_REHEARSAL)
MODE_LABELS = {MODE_LIVE: "Live OpenAI", MODE_REHEARSAL: "Scripted rehearsal"}

REHEARSAL_MODEL_NAME = "scripted-rehearsal"
# Live default, chosen on 2026-12-05: OpenAI's model docs list gpt-6-luna with
# function calling and structured outputs in the Responses API, and the A9 live
# tests passed with it (tests/live). OPENAI_MODEL overrides it.
DEFAULT_LIVE_MODEL = "gpt-6-luna"

MODE_FILE = "mode.json"


class ModeError(ValueError):
    pass


def mode_path(data_dir: Path) -> Path:
    return Path(data_dir) / MODE_FILE


def read_mode(data_dir: Path, env: Mapping[str, str] | None = None) -> str:
    """The persisted mode, else DEMO_MODE from the environment, else live."""
    env = os.environ if env is None else env
    path = mode_path(data_dir)
    if path.exists():
        try:
            mode = json.loads(path.read_text()).get("mode")
        except (OSError, ValueError) as exc:
            raise ModeError(f"cannot read {path}: {exc}") from exc
        if mode not in MODES:
            raise ModeError(f"{path} holds unknown mode {mode!r}")
        return mode
    mode = env.get("DEMO_MODE", "").strip() or MODE_LIVE
    if mode not in MODES:
        raise ModeError(f"DEMO_MODE must be one of {MODES}, got {mode!r}")
    return mode


def write_mode(data_dir: Path, mode: str) -> Path:
    if mode not in MODES:
        raise ModeError(f"unknown mode {mode!r}")
    path = mode_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"mode": mode}) + "\n")
    tmp.replace(path)
    return path


def resolve_model(mode: str, env: Mapping[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    if mode == MODE_REHEARSAL:
        return REHEARSAL_MODEL_NAME
    return env.get("OPENAI_MODEL", "").strip() or DEFAULT_LIVE_MODEL
