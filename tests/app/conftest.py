"""The web app and the agent Worker as real subprocesses on loopback ports with
their own data directory, a unique task queue and Workflow ID prefix."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
import uuid
from urllib.parse import urlparse

import httpx
import pytest

from shared.config import PROJECT_ROOT
from shared.modes import write_mode
from tests.support import free_port, telecom_api  # noqa: F401


def wait_http(url: str, proc: subprocess.Popen, timeout: float = 20) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            if httpx.get(url, timeout=1).status_code == 200:
                return
        except httpx.TransportError:
            pass
        if proc.poll() is not None:
            raise RuntimeError(f"{proc.args} exited with {proc.returncode}")
        if time.monotonic() > deadline:
            raise RuntimeError(f"{url} not ready")
        time.sleep(0.1)


class Stack:
    def __init__(self, env: dict, data_dir, web_url: str, worker_status_url: str):
        self.env = env
        self.data_dir = data_dir
        self.web_url = web_url
        self.worker_status_url = worker_status_url
        self.web: subprocess.Popen | None = None
        self.worker: subprocess.Popen | None = None

    def _spawn(self, module: str, env: dict) -> subprocess.Popen:
        log = open(self.data_dir / f"{module}.log", "a")
        return subprocess.Popen([sys.executable, "-m", module], cwd=PROJECT_ROOT, env=env, stdout=log, stderr=log)

    def start_web(self) -> None:
        # Deliberately export a fake key: the web app must drop it.
        self.web = self._spawn("app", {**self.env, "OPENAI_API_KEY": "sk-test-not-a-real-key"})
        wait_http(f"{self.web_url}/health", self.web)

    def start_worker(self) -> None:
        env = dict(self.env)
        env.pop("OPENAI_API_KEY", None)
        self.worker = self._spawn("worker", env)
        wait_http(f"{self.worker_status_url}/health", self.worker)

    def stop_worker(self, sig=signal.SIGTERM) -> None:
        if self.worker and self.worker.poll() is None:
            self.worker.send_signal(sig)
            self.worker.wait(timeout=30)

    def stop(self) -> None:
        self.stop_worker()
        if self.web and self.web.poll() is None:
            self.web.terminate()
            self.web.wait(timeout=10)


@pytest.fixture(scope="module")
def stack(tmp_path_factory, telecom_api):  # noqa: F811
    run = uuid.uuid4().hex[:8]
    data_dir = tmp_path_factory.mktemp(f"app-{run}")
    write_mode(data_dir, "rehearsal")
    web_port, status_port = free_port(), free_port()
    env = {
        **os.environ,
        "DATA_DIR": str(data_dir),
        "WEB_PORT": str(web_port),
        "WORKER_STATUS_PORT": str(status_port),
        "TELECOM_API_PORT": str(urlparse(telecom_api.base_url).port),
        "TASK_QUEUE": f"test-app-{run}",
        "WORKFLOW_ID_PREFIX": f"test-app-{run}-",
        "APP_ENABLE_TEST_OPTIONS": "1",
    }
    env.pop("OPENAI_API_KEY", None)
    s = Stack(env, data_dir, f"http://127.0.0.1:{web_port}", f"http://127.0.0.1:{status_port}")
    s.start_web()
    s.start_worker()
    yield s
    s.stop()
