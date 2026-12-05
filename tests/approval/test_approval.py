"""Approval bound to the proposal, and the Query-free projection path."""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from app.cases import DecisionRefused, case_view, send_decision
from app.store import CaseStore
from shared.config import load_settings
from tests.support import start_case
from worker.contract import MODE_REHEARSAL
from worker.runtime import build_worker, connect_worker_client

STOP = {"awaiting_approval", "completed", "blocked", "error", "needs_clarification", "rejected"}


async def wait_projection(store: CaseStore, case_id: str, statuses: set[str], timeout: float = 90) -> dict:
    """Poll the web app's cases table, never the Workflow."""
    deadline = time.monotonic() + timeout
    view = None
    while time.monotonic() < deadline:
        view = case_view(store, case_id)
        if view and view["status"] in statuses:
            return view
        await asyncio.sleep(0.25)
    raise AssertionError(f"{case_id} never reached {statuses}: {view and view['status']}")


async def wait_order_count(store: CaseStore, case_id: str, n: int, timeout: float = 60) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        view = case_view(store, case_id)
        if view["status"] == "completed" and view["order_count"] == n:
            return view
        await asyncio.sleep(0.25)
    raise AssertionError(f"{case_id}: {case_view(store, case_id)}")


async def test_a4_first_valid_decision_wins(worker, app_client, task_queue, id_prefix, web_app, telecom_api):
    case_id = id_prefix + "dupes"
    handle = await start_case(app_client, task_queue, case_id, store=web_app.store)
    view = await wait_projection(web_app.store, case_id, STOP)
    assert view["status"] == "awaiting_approval"
    pid = view["state"]["proposal"]["proposal_id"]
    for payload in [
        {"proposal_id": "prop-someone-else", "decision": "approve", "decision_id": "x"},
        {"proposal_id": pid, "decision": "maybe", "decision_id": "y"},
        {"proposal_id": pid, "decision": "approve", "decision_id": "d1"},
        {"proposal_id": pid, "decision": "approve", "decision_id": "d1"},
        {"proposal_id": pid, "decision": "reject", "decision_id": "d2"},
    ]:
        await handle.signal("submit_decision", payload)
    result = await asyncio.wait_for(handle.result(), timeout=60)
    assert result["status"] == "completed"
    assert result["decision"]["decision_id"] == "d1" and result["decision"]["decision"] == "approve"
    reasons = [d["ignored_because"] for d in result["ignored_decisions"]]
    assert reasons[:2] == ["the decision is for a different proposal", "unknown decision"]
    assert len(reasons) == 4
    orders = telecom_api.orders(case_id)
    assert orders["order_counts"] == {"st-louis": 1}
    assert len(orders["attempts"]) == 1


async def test_a4_double_click_and_conflict_through_web_app(worker, app_client, task_queue, id_prefix, web_app, telecom_api):
    case_id = id_prefix + "double-click"
    await start_case(app_client, task_queue, case_id, store=web_app.store)
    view = await wait_projection(web_app.store, case_id, STOP)
    pid = view["state"]["proposal"]["proposal_id"]
    receipts = await asyncio.gather(*[send_decision(app_client, web_app.store, case_id, pid, "approve") for _ in range(3)])
    assert {r["decision_id"] for r in receipts} == {f"{case_id}:{pid}"}
    with pytest.raises(DecisionRefused):
        await send_decision(app_client, web_app.store, case_id, pid, "reject")
    with pytest.raises(DecisionRefused):
        await send_decision(app_client, web_app.store, case_id, "prop-stale", "approve")
    view = await wait_order_count(web_app.store, case_id, 1)
    assert view["decision_status"] == "processed"
    assert telecom_api.orders(case_id)["order_counts"] == {"st-louis": 1}


async def test_a5_reject_creates_zero_orders(worker, app_client, task_queue, id_prefix, web_app, telecom_api):
    case_id = id_prefix + "reject"
    await start_case(app_client, task_queue, case_id, store=web_app.store)
    view = await wait_projection(web_app.store, case_id, STOP)
    await send_decision(app_client, web_app.store, case_id, view["state"]["proposal"]["proposal_id"], "reject")
    view = await wait_projection(web_app.store, case_id, {"rejected"}, timeout=30)
    assert view["order_count"] == 0 and view["decision_status"] == "processed"
    assert telecom_api.orders(case_id) == {"case_id": case_id, "orders": [], "order_counts": {}, "attempts": []}


@pytest.mark.parametrize("request_text", ["Tulsa only at 1 Gbps", "St. Louis only at 2 Gbps"])
async def test_a5_all_blocked_finishes_without_approval(worker, app_client, task_queue, id_prefix, web_app, telecom_api, request_text):
    case_id = id_prefix + "blocked-" + request_text.split()[0].lower().strip(".")
    handle = await start_case(app_client, task_queue, case_id, request_text=request_text, store=web_app.store)
    result = await asyncio.wait_for(handle.result(), timeout=60)
    assert result["status"] == "blocked" and result["proposal"] is None and result["decision"] is None
    view = await wait_projection(web_app.store, case_id, {"blocked"}, timeout=10)
    assert view["order_count"] == 0
    statuses = []
    async for event in handle.fetch_history_events():
        if event.HasField("activity_task_scheduled_event_attributes") and \
                event.activity_task_scheduled_event_attributes.activity_type.name == "publish_case_state":
            payload = event.activity_task_scheduled_event_attributes.input.payloads[0].data
            statuses.append(payload)
    assert statuses and not any(b'"awaiting_approval"' in p for p in statuses)
    assert telecom_api.orders(case_id)["orders"] == []


async def test_orders_only_after_approval(worker, app_client, task_queue, id_prefix, web_app, telecom_api):
    case_id = id_prefix + "wait"
    await start_case(app_client, task_queue, case_id, store=web_app.store)
    view = await wait_projection(web_app.store, case_id, STOP)
    await asyncio.sleep(2)
    assert view["order_count"] == 0
    assert telecom_api.orders(case_id)["attempts"] == []
    await send_decision(app_client, web_app.store, case_id, view["state"]["proposal"]["proposal_id"], "approve")
    await wait_order_count(web_app.store, case_id, 1)


async def test_a2_offline_approval_without_queries(app_client, telecom_api, web_app, task_queue, id_prefix, monkeypatch):
    monkeypatch.setenv("TELECOM_API_URL", telecom_api.base_url)
    monkeypatch.setenv("WEB_APP_URL", web_app.base_url)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    case_id = id_prefix + "offline"
    worker_client = await connect_worker_client(load_settings(), MODE_REHEARSAL)
    worker = build_worker(worker_client, task_queue)
    async with worker:
        handle = await start_case(app_client, task_queue, case_id, store=web_app.store)
        view = await wait_projection(web_app.store, case_id, STOP)
        assert view["status"] == "awaiting_approval"
        run_id = view["run_id"]
        evidence_before = len(view["state"]["evidence"])
    # The Worker is stopped. Approve through the web app path.
    pid = view["state"]["proposal"]["proposal_id"]
    receipt = await send_decision(app_client, web_app.store, case_id, pid, "approve")
    assert receipt["status"] == "sent"
    # A fresh store object reads the same file, as a page reload would; no Query is involved.
    reloaded = case_view(CaseStore(web_app.store.db_path), case_id)
    assert reloaded["decision_status"] == "queued"
    assert reloaded["decision_label"] == "Approval received by Temporal"
    assert reloaded["order_count"] == 0 and reloaded["status"] == "awaiting_approval"
    # The same page over HTTP.
    page = httpx.get(f"{web_app.base_url}/api/cases/{case_id}", timeout=5).json()
    assert page["decision_label"] == "Approval received by Temporal" and page["order_count"] == 0
    await asyncio.sleep(2)
    assert telecom_api.orders(case_id) == {"case_id": case_id, "orders": [], "order_counts": {}, "attempts": []}

    # Restart the Worker: the same execution processes the decision.
    worker = build_worker(await connect_worker_client(load_settings(), MODE_REHEARSAL), task_queue)
    async with worker:
        view = await wait_order_count(web_app.store, case_id, 1)
        result = await asyncio.wait_for(handle.result(), timeout=30)
    assert view["run_id"] == run_id
    desc = await handle.describe()
    assert desc.run_id == run_id
    assert view["decision_status"] == "processed"
    assert result["decision"]["decision_id"] == f"{case_id}:{pid}" and result["ignored_decisions"] == []
    assert len(result["evidence"]) == evidence_before
    assert telecom_api.orders(case_id)["order_counts"] == {"st-louis": 1}


async def test_send_is_safe_across_failure_before_receipt(worker, app_client, task_queue, id_prefix, web_app, telecom_api, monkeypatch):
    case_id = id_prefix + "lost-receipt"
    handle = await start_case(app_client, task_queue, case_id, store=web_app.store)
    view = await wait_projection(web_app.store, case_id, STOP)
    pid = view["state"]["proposal"]["proposal_id"]
    real = web_app.store.mark_sent
    calls = {"n": 0}

    def crash_once(decision_id):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("simulated crash after the Signal was sent")
        return real(decision_id)

    monkeypatch.setattr(web_app.store, "mark_sent", crash_once)
    with pytest.raises(RuntimeError):
        await send_decision(app_client, web_app.store, case_id, pid, "approve")
    assert case_view(web_app.store, case_id)["decision_status"] in ("sending", "processed")
    receipt = await send_decision(app_client, web_app.store, case_id, pid, "approve")
    assert receipt["status"] == "sent"
    result = await asyncio.wait_for(handle.result(), timeout=60)
    assert result["status"] == "completed"
    assert [d["ignored_because"] for d in result["ignored_decisions"]] in ([], ["a decision was already applied"], ["the case no longer accepts decisions"])
    assert telecom_api.orders(case_id)["order_counts"] == {"st-louis": 1}


def test_stale_projection_ignored(web_app):
    store = web_app.store
    store.create_case(case_id="stale-1", submit_token="stale-1", request_text="x", mode="rehearsal", model="m", faults={})
    post = lambda seq, status: httpx.post(f"{web_app.base_url}/internal/cases/stale-1/state",
                                         json={"case_id": "stale-1", "seq": seq, "status": status}, timeout=5).json()
    assert post(5, "awaiting_approval")["applied"] is True
    assert post(3, "investigating")["applied"] is False
    assert post(5, "investigating")["applied"] is False
    assert case_view(store, "stale-1")["status"] == "awaiting_approval"
    assert post(6, "completed")["applied"] is True
    unknown = httpx.post(f"{web_app.base_url}/internal/cases/nope/state", json={"seq": 1}, timeout=5)
    assert unknown.status_code == 404
