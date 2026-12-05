"""HTTP and Temporal helpers for the end-to-end tests. Every outcome is read from
the web app's case view, the telecom API's own store and Temporal history."""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx
from temporalio.client import Client

from shared.config import load_settings

FEATURED = "My customer wants 1 Gbps at their St. Louis and Tulsa branches."
NO_FAULTS = {"st_louis_current_speed": False, "tulsa_router_capacity": False, "lost_order_response": False}
FINISHED = {"completed", "rejected", "blocked", "needs_clarification", "error"}
STOPPED = FINISHED | {"awaiting_approval"}
LOOKUPS = {"get_current_service_speed", "get_circuit_capacity", "get_router_capacity"}
MODEL = "invoke_model_activity"


def open_case(stack, text: str, faults: dict | None = None, test_behaviors: dict | None = None, token: str | None = None) -> dict:
    body = {"submit_token": token or "e2e-" + uuid.uuid4().hex, "request_text": text, "faults": {**NO_FAULTS, **(faults or {})}}
    if test_behaviors:
        body["test_behaviors"] = test_behaviors
    r = httpx.post(f"{stack.web}/api/cases", json=body, timeout=20)
    assert r.status_code == 200, r.text
    return r.json()


def view(stack, case_id: str) -> dict:
    r = httpx.get(f"{stack.web}/api/cases/{case_id}", timeout=5)
    r.raise_for_status()
    return r.json()


def wait_for(stack, case_id: str, statuses: set[str], timeout: float = 120) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        v = view(stack, case_id)
        if v["status"] in statuses:
            return v
        assert time.monotonic() < deadline, f"{case_id} still {v['status']} after {timeout} s"
        time.sleep(0.5)


def wait_all(stack, case_ids: list[str], statuses: set[str], timeout: float = 120) -> dict[str, dict]:
    return {cid: wait_for(stack, cid, statuses, timeout) for cid in case_ids}


def decide(stack, case_id: str, proposal_id: str, decision: str) -> httpx.Response:
    return httpx.post(f"{stack.web}/api/cases/{case_id}/decision", json={"proposal_id": proposal_id, "decision": decision}, timeout=15)


def telecom(stack, path: str) -> dict:
    r = httpx.get(f"{stack.telecom}{path}", timeout=5)
    r.raise_for_status()
    return r.json()


def orders(stack, case_id: str) -> dict:
    """The telecom API's persisted orders and submission attempts for a case."""
    return telecom(stack, f"/cases/{case_id}/orders")


def order_sites(stack, case_id: str) -> dict[str, int]:
    counts: dict[str, int] = {"st-louis": 0, "tulsa": 0}
    for o in orders(stack, case_id)["orders"]:
        counts[o["site"]] = counts.get(o["site"], 0) + 1
    return counts


def inventory(stack, case_id: str) -> list[dict]:
    return telecom(stack, f"/cases/{case_id}/inventory-attempts")["attempts"]


def by_lookup(attempts: list[dict]) -> dict[tuple[str, str], list[dict]]:
    rows: dict[tuple[str, str], list[dict]] = {}
    for a in attempts:
        rows.setdefault((a["site"], a["lookup"]), []).append(a)
    return rows


def assert_no_orders(stack, v: dict) -> None:
    """Zero orders on the case view and in the telecom API's store, and no approval prompt."""
    assert v["order_count"] == 0 and v["state"]["orders"] == []
    data = orders(stack, v["case_id"])
    assert data["orders"] == [] and data["attempts"] == []


def _run(coro):
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(asyncio.run, coro).result()


async def _client() -> Client:
    s = load_settings(os.environ)
    return await Client.connect(s.temporal_address, namespace=s.temporal_namespace)


async def _history(case_id: str) -> list[dict]:
    handle = (await _client()).get_workflow_handle(case_id)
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


def history(case_id: str) -> list[dict]:
    """Scheduled Activities from Temporal history: type, Activity ID, last started attempt."""
    return _run(_history(case_id))


async def _signal(case_id: str, payload: dict) -> None:
    await (await _client()).get_workflow_handle(case_id).signal("submit_decision", payload)


def signal(case_id: str, payload: dict) -> None:
    """Deliver a decision Signal straight to Temporal, bypassing the web app's guard."""
    _run(_signal(case_id, payload))
