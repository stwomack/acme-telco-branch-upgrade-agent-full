"""Lifecycle scripts against real processes, each test in its own data directory,
ports and task queue. Temporal is the presenter's and is never started here."""

from __future__ import annotations

import http.server
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import httpx
import pytest

from shared.config import PROJECT_ROOT
from tests.support import free_port

SCRIPTS = PROJECT_ROOT / "scripts"
FEATURED = "My customer wants 1 Gbps at their St. Louis and Tulsa branches."


class Env:
    def __init__(self, tmp: Path, **extra: str):
        run = uuid.uuid4().hex[:8]
        self.data_dir = tmp / f"data-{run}"
        self.web_port, self.telecom_port, self.status_port = free_port(), free_port(), free_port()
        self.vars = {
            **os.environ,
            "DATA_DIR": str(self.data_dir),
            "WEB_PORT": str(self.web_port),
            "TELECOM_API_PORT": str(self.telecom_port),
            "WORKER_STATUS_PORT": str(self.status_port),
            "TASK_QUEUE": f"test-scripts-{run}",
            "WORKFLOW_ID_PREFIX": f"test-scripts-{run}-",
            "START_TIMEOUT": "30",
            **extra,
        }
        self.vars.pop("OPENAI_API_KEY", None)
        if "OPENAI_API_KEY" in extra:
            self.vars["OPENAI_API_KEY"] = extra["OPENAI_API_KEY"]

    def run(self, script: str, *args: str, cwd: Path | None = None, timeout: float = 90, **override: str) -> subprocess.CompletedProcess:
        env = {**self.vars, **override}
        return subprocess.run([str(SCRIPTS / script), *args], cwd=cwd or Path("/"), env=env, capture_output=True, text=True, timeout=timeout)

    def pid(self, component: str) -> int | None:
        path = self.data_dir / "run" / f"{component}.json"
        return json.loads(path.read_text())["pid"] if path.exists() else None

    @property
    def web(self) -> str:
        return f"http://127.0.0.1:{self.web_port}"


def alive(pid: int | None) -> bool:
    if not pid:
        return False
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(out) and not out.startswith("Z")


def process_env(pid: int) -> str:
    """The environment a process started with (macOS: ps -E, Linux: /proc)."""
    proc = Path(f"/proc/{pid}/environ")
    if proc.exists():
        return proc.read_bytes().replace(b"\0", b"\n").decode(errors="replace")
    return subprocess.run(["ps", "-E", "-ww", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.run("stop.sh")


def test_a08_start_rehearsal_status_repeat_and_stop(env):
    r = env.run("start.sh", "--rehearsal")
    assert r.returncode == 0, r.stderr + r.stdout
    assert f"App:              {env.web}" in r.stdout
    assert "Temporal Web UI:  http://localhost:8233/namespaces/default/workflows" in r.stdout
    assert "Temporal: reachable at localhost:7233" in r.stdout
    pids = {c: env.pid(c) for c in ("telecom-api", "worker", "web")}
    assert all(alive(p) for p in pids.values())
    for c in pids:
        assert (env.data_dir / "logs" / f"{c}.log").exists()
    assert json.loads((env.data_dir / "mode.json").read_text())["mode"] == "rehearsal"

    # A case survives a repeated start and a full stop/start.
    case = httpx.post(f"{env.web}/api/cases", json={"submit_token": "tok-" + uuid.uuid4().hex, "request_text": FEATURED}, timeout=15).json()
    again = env.run("start.sh", "--rehearsal")
    assert again.returncode == 0 and again.stdout.count("already running") == 3
    assert {c: env.pid(c) for c in pids} == pids

    status = env.run("status.sh")
    assert status.returncode == 0
    assert "Scripted rehearsal" in status.stdout and "Worker available: yes" in status.stdout
    assert case["case_id"] in status.stdout

    stop = env.run("stop.sh")
    assert stop.returncode == 0 and not any(alive(p) for p in pids.values())
    assert env.run("stop.sh").returncode == 0  # repeat is safe
    assert env.run("start.sh", "--rehearsal").returncode == 0
    view = httpx.get(f"{env.web}/api/cases/{case['case_id']}", timeout=5)
    assert view.status_code == 200 and view.json()["case_id"] == case["case_id"]


def test_a08_mode_mismatch_and_persisted_mode_after_crash(env):
    assert env.run("start.sh", "--rehearsal").returncode == 0
    r = env.run("start.sh", "--live", OPENAI_API_KEY="sk-test-not-real")
    assert r.returncode != 0 and "mode mismatch" in r.stderr
    worker = env.pid("worker")

    crash = env.run("worker-crash.sh")
    assert crash.returncode == 0, crash.stderr
    assert f"sent SIGKILL to PID {worker}" in crash.stdout
    assert "Restart it with: ./scripts/worker-start.sh" in crash.stdout
    assert not alive(worker)
    assert env.run("worker-crash.sh").returncode != 0  # nothing verified to kill

    status = env.run("status.sh")
    assert status.returncode == 0 and "agent Worker:     stopped" in status.stdout
    assert "Worker available: no" in status.stdout and "web app:          running" in status.stdout
    assert httpx.get(f"{env.web}/api/worker-status", timeout=5).json()["online"] is False

    restart = env.run("worker-start.sh")
    assert restart.returncode == 0 and "Scripted rehearsal" in restart.stdout
    assert httpx.get(f"http://127.0.0.1:{env.status_port}/health", timeout=5).json()["mode"] == "rehearsal"


def test_a08_worker_crash_takes_no_timing_options():
    text = (SCRIPTS / "worker-crash.sh").read_text()
    assert "sleep" not in text and "--delay" not in text and "--after" not in text


def test_a08_components_independent_and_repeatable(env):
    for _ in range(2):
        assert env.run("telecom-api-start.sh").returncode == 0
    telecom = env.pid("telecom-api")
    assert env.run("worker-start.sh", DEMO_MODE="rehearsal").returncode == 0
    assert env.run("web-start.sh").returncode == 0
    assert env.run("web-start.sh").returncode == 0
    for _ in range(2):
        assert env.run("web-stop.sh").returncode == 0
    assert env.pid("web") is None and env.pid("telecom-api") == telecom and alive(telecom)
    for _ in range(2):
        assert env.run("worker-stop.sh").returncode == 0
    assert alive(telecom)
    for _ in range(2):
        assert env.run("telecom-api-stop.sh").returncode == 0
    assert not alive(telecom)


def test_a08_stale_pid_file_is_never_signaled(env):
    run = env.data_dir / "run"
    run.mkdir(parents=True)
    # Our own PID with a different start time: a recycled PID. It must not be signaled.
    (run / "web.json").write_text(json.dumps({"pid": os.getpid(), "start_time": "Thu Jan  1 00:00:00 1970", "command": "python -m app"}))
    # A PID that does not exist.
    (run / "telecom-api.json").write_text(json.dumps({"pid": 999999, "start_time": "x", "command": "y"}))
    r = env.run("stop.sh")
    assert r.returncode == 0 and "removed stale PID file" in r.stdout
    assert not (run / "web.json").exists() and not (run / "telecom-api.json").exists()
    (run / "telecom-api.json").write_text(json.dumps({"pid": 999999, "start_time": "x", "command": "y"}))
    r = env.run("telecom-api-start.sh")
    assert r.returncode == 0 and "removed stale PID file" in r.stdout and alive(env.pid("telecom-api"))


def test_a08_occupied_port_named_and_cleanup_limited_to_this_invocation(env):
    assert env.run("telecom-api-start.sh").returncode == 0  # started by an earlier invocation
    telecom = env.pid("telecom-api")
    with socket.socket() as blocker:
        blocker.bind(("127.0.0.1", env.web_port))
        blocker.listen(1)
        r = env.run("start.sh", "--rehearsal")
    assert r.returncode != 0
    assert f"web app: port {env.web_port}" in r.stderr
    assert "cleaning up: stopping the agent Worker this start launched" in r.stdout
    assert env.pid("worker") is None
    assert env.pid("telecom-api") == telecom and alive(telecom)  # not started by this invocation, left alone


def test_a08_unreachable_temporal_fails_without_launching(tmp_path):
    port = free_port()
    e = Env(tmp_path, TEMPORAL_ADDRESS=f"127.0.0.1:{port}", TEMPORAL_CHECK_TIMEOUT="3")
    r = e.run("start.sh", "--rehearsal")
    assert r.returncode != 0
    assert f"Temporal is not reachable at 127.0.0.1:{port} (Namespace default)" in r.stderr
    assert not (e.data_dir / "run").exists() or not list((e.data_dir / "run").glob("*.json"))
    with socket.socket() as s:
        assert s.connect_ex(("127.0.0.1", port)) != 0  # nothing was launched on that address


def test_a08_live_without_key_fails_clearly(env):
    r = env.run("start.sh")
    assert r.returncode != 0 and "Live OpenAI mode needs OPENAI_API_KEY" in r.stderr
    assert env.pid("worker") is None and env.pid("web") is None and env.pid("telecom-api") is None


class _ModelCheckStub(http.server.BaseHTTPRequestHandler):
    """Answers start.sh's OpenAI model check so a fake key can start live mode offline."""

    def do_GET(self):  # noqa: N802
        body = json.dumps({"id": self.path.rsplit("/", 1)[-1], "object": "model"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def test_a08_key_reaches_only_the_worker(tmp_path):
    stub = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _ModelCheckStub)
    threading.Thread(target=stub.serve_forever, daemon=True).start()
    e = Env(tmp_path, OPENAI_API_KEY="sk-test-only-worker-sees-this",
            OPENAI_BASE_URL=f"http://127.0.0.1:{stub.server_address[1]}/v1")
    try:
        r = e.run("start.sh", "--live")
        assert r.returncode == 0, r.stderr
        assert "OPENAI_API_KEY=sk-test-only-worker-sees-this" in process_env(e.pid("worker"))
        for c in ("web", "telecom-api"):
            assert "OPENAI_API_KEY" not in process_env(e.pid(c)), c
        assert httpx.get(f"{e.web}/health", timeout=5).json()["openai_key_in_env"] is False
    finally:
        e.run("stop.sh")
        stub.shutdown()


def test_a08_scripts_work_from_any_directory(env, tmp_path):
    r = env.run("status.sh", cwd=tmp_path)
    assert r.returncode == 0 and "Mode:" in r.stdout
