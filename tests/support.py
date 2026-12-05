"""Integration fixtures shared by tests/workflow and tests/approval.

A real telecom API subprocess, the web app's publish endpoint on a loopback
port with its own SQLite store, an in-process Worker on a unique task queue
against the presenter's Temporal Service, and an app Client."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from temporalio.client import Client, WorkflowHandle

import uvicorn

from app.main import create_app as create_web_app
from app.store import CaseStore
from shared.config import PROJECT_ROOT, load_settings
from shared.temporal import connect_app_client
from worker.contract import MODE_REHEARSAL, WORKFLOW_TYPE
from worker.rehearsal import REHEARSAL_MODEL_NAME
from worker.runtime import build_worker, connect_worker_client

FEATURED = (
    "My customer wants 1 Gbps at their St. Louis and Tulsa branches. Which sites can we upgrade "
    "using their existing equipment? Prepare the eligible orders for my review."
)
NO_FAULTS = {"st_louis_current_speed": False, "tulsa_router_capacity": False, "lost_order_response": False}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class TelecomAPI:
    def __init__(self, base_url: str, proc: subprocess.Popen, data_dir: Path):
        self.base_url = base_url
        self.proc = proc
        self.data_dir = data_dir

    def attempts(self, case_id: str) -> list[dict]:
        return httpx.get(f"{self.base_url}/cases/{case_id}/inventory-attempts", timeout=5).json()["attempts"]

    def orders(self, case_id: str) -> dict:
        return httpx.get(f"{self.base_url}/cases/{case_id}/orders", timeout=5).json()


@pytest.fixture(scope="session")
def telecom_api(tmp_path_factory) -> TelecomAPI:
    data_dir = tmp_path_factory.mktemp("telecom-data")
    port = free_port()
    env = {**os.environ, "DATA_DIR": str(data_dir), "TELECOM_API_PORT": str(port), "TELECOM_ENABLE_TEST_SWITCHES": "1"}
    env.pop("OPENAI_API_KEY", None)
    log = open(data_dir / "telecom.log", "w")
    proc = subprocess.Popen([sys.executable, "-m", "services.telecom"], cwd=PROJECT_ROOT, env=env, stdout=log, stderr=log)
    base = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 15
    while True:
        try:
            if httpx.get(f"{base}/health", timeout=1).status_code == 200:
                break
        except httpx.TransportError:
            pass
        if proc.poll() is not None or time.monotonic() > deadline:
            raise RuntimeError("telecom API did not start")
        time.sleep(0.1)
    yield TelecomAPI(base, proc, data_dir)
    proc.terminate()
    proc.wait(timeout=10)
    log.close()


class WebApp:
    def __init__(self, base_url: str, store: CaseStore, server: uvicorn.Server, thread: threading.Thread):
        self.base_url = base_url
        self.store = store
        self.server = server
        self.thread = thread


@pytest.fixture(scope="session")
def web_app(tmp_path_factory) -> WebApp:
    data_dir = tmp_path_factory.mktemp("web-data")
    store = CaseStore(data_dir / "web.sqlite3")
    port = free_port()
    settings = load_settings({"DATA_DIR": str(data_dir), "WEB_PORT": str(port), "DEMO_MODE": "rehearsal"})
    server = uvicorn.Server(uvicorn.Config(create_web_app(settings, store), host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 15
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("web app did not start")
        time.sleep(0.05)
    yield WebApp(base, store, server, thread)
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture
def run_id() -> str:
    return uuid.uuid4().hex[:8]


@pytest.fixture
def task_queue(run_id) -> str:
    return f"test-wf-{run_id}"


@pytest.fixture
def id_prefix(run_id) -> str:
    return f"test-wf-{run_id}-"


@pytest_asyncio.fixture
async def worker(telecom_api, web_app, task_queue, monkeypatch) -> AsyncIterator[None]:
    monkeypatch.setenv("TELECOM_API_URL", telecom_api.base_url)
    monkeypatch.setenv("WEB_APP_URL", web_app.base_url)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    client = await connect_worker_client(load_settings(), MODE_REHEARSAL)
    async with build_worker(client, task_queue):
        yield


@pytest_asyncio.fixture
async def app_client() -> Client:
    return await connect_app_client(load_settings())


async def start_case(
    client: Client,
    task_queue: str,
    case_id: str,
    request_text: str = FEATURED,
    faults: dict | None = None,
    test_behaviors: dict | None = None,
    store: CaseStore | None = None,
) -> WorkflowHandle:
    faults = faults if faults is not None else dict(NO_FAULTS)
    if store is not None:
        store.create_case(case_id=case_id, submit_token=case_id, request_text=request_text, mode=MODE_REHEARSAL,
                          model=REHEARSAL_MODEL_NAME, faults=faults)
    handle = await client.start_workflow(
        WORKFLOW_TYPE,
        {
            "case_id": case_id,
            "request_text": request_text,
            "mode": MODE_REHEARSAL,
            "model": REHEARSAL_MODEL_NAME,
            "faults": faults,
            "submit_token": case_id,
            "test_behaviors": test_behaviors,
        },
        id=case_id,
        task_queue=task_queue,
    )
    if store is not None:
        store.set_run_id(case_id, handle.result_run_id or handle.first_execution_run_id or "")
    return handle


async def wait_for_status(handle: WorkflowHandle, statuses: set[str], timeout: float = 120) -> dict:
    import asyncio

    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            last = await handle.query("get_case_state")
            if last["status"] in statuses:
                return last
        except Exception:
            pass
        await asyncio.sleep(0.5)
    raise AssertionError(f"case {handle.id} did not reach {statuses}; last state {last and last.get('status')}: {last}")


async def history_activities(handle: WorkflowHandle) -> list[dict]:
    """Scheduled Activities with their type, ID and the attempt recorded at start."""
    scheduled: dict[int, dict] = {}
    async for event in handle.fetch_history_events():
        if event.HasField("activity_task_scheduled_event_attributes"):
            a = event.activity_task_scheduled_event_attributes
            scheduled[event.event_id] = {"type": a.activity_type.name, "activity_id": a.activity_id, "attempt": None, "completed": False}
        elif event.HasField("activity_task_started_event_attributes"):
            a = event.activity_task_started_event_attributes
            scheduled[a.scheduled_event_id]["attempt"] = a.attempt
        elif event.HasField("activity_task_completed_event_attributes"):
            scheduled[event.activity_task_completed_event_attributes.scheduled_event_id]["completed"] = True
    return list(scheduled.values())
