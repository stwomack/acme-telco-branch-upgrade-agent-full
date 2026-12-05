"""Shared browser fixtures: an isolated rehearsal stack started through the lifecycle scripts, plus a browser.

Each run gets its own data directory, ports, task queue and Workflow ID prefix, so
the presenter's demo stack and data are never touched. Temporal is the presenter's."""

from __future__ import annotations

import json
import os
import subprocess
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import pytest
from playwright.sync_api import sync_playwright

from shared.config import PROJECT_ROOT
from tests.support import free_port

SCRIPTS = PROJECT_ROOT / "scripts"


@dataclass
class BrowserStack:
    data_dir: Path
    env: dict
    web: str
    telecom: str

    def script(self, name: str, *args: str, timeout: float = 90) -> subprocess.CompletedProcess:
        return subprocess.run([str(SCRIPTS / name), *args], env=self.env, capture_output=True, text=True, timeout=timeout)

    def pid(self, component: str) -> int | None:
        path = self.data_dir / "run" / f"{component}.json"
        return json.loads(path.read_text())["pid"] if path.exists() else None


@contextmanager
def running_stack(tmp_path_factory, label: str, mode: str = "rehearsal", **extra: str) -> Iterator[BrowserStack]:
    """Start a stack through start.sh with its own data, ports and queue. Rehearsal never sees the key."""
    run = uuid.uuid4().hex[:8]
    data_dir = tmp_path_factory.mktemp(label) / f"data-{run}"
    web_port, telecom_port, status_port = free_port(), free_port(), free_port()
    env = {
        **os.environ,
        "DATA_DIR": str(data_dir),
        "WEB_PORT": str(web_port),
        "TELECOM_API_PORT": str(telecom_port),
        "WORKER_STATUS_PORT": str(status_port),
        "TASK_QUEUE": f"test-{label}-{run}",
        "WORKFLOW_ID_PREFIX": f"test-{label}-{run}-",
        "START_TIMEOUT": "30",
        **extra,
    }
    if mode != "live":
        env.pop("OPENAI_API_KEY", None)
    s = BrowserStack(data_dir, env, f"http://127.0.0.1:{web_port}", f"http://127.0.0.1:{telecom_port}")
    started = s.script("start.sh", f"--{mode}")
    assert started.returncode == 0, started.stderr + started.stdout
    try:
        yield s
    finally:
        s.script("stop.sh")


@pytest.fixture(scope="module")
def stack(tmp_path_factory):
    with running_stack(tmp_path_factory, "browser") as s:
        yield s


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch()
        try:
            yield b
        finally:
            b.close()


@pytest.fixture
def page(browser):
    context = browser.new_context(viewport={"width": 1440, "height": 960})
    pg = context.new_page()
    errors: list[str] = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    yield pg
    context.close()
    assert not errors, errors
