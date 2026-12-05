"""A4: double clicks in the browser and duplicate or conflicting decision Signals
delivered straight to an open case."""

from __future__ import annotations

import re
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx
from playwright.sync_api import expect

from tests.e2e.helpers import FEATURED, NO_FAULTS, decide, open_case, order_sites, orders, signal, wait_for


def case_ids(stack) -> list[str]:
    return [c["case_id"] for c in httpx.get(f"{stack.web}/api/cases", timeout=5).json()["cases"]]


def test_a04_double_click_submit_and_approve(stack, page):
    before = set(case_ids(stack))
    page.goto(stack.web + "/")
    page.click("#controls-toggle")
    page.uncheck("#fault-stl")  # no lookup fault: keep the test short
    page.keyboard.press("Escape")
    page.locator("#input").fill(FEATURED)
    page.locator("#send").dblclick()
    page.wait_for_url(re.compile(r"/cases/[A-Za-z0-9_-]+$"))
    case_id = page.url.rsplit("/", 1)[1]
    expect(page.locator(".approval-card")).to_be_visible(timeout=60_000)
    created = set(case_ids(stack)) - before
    assert created == {case_id}  # one case for the original submit token

    page.locator(".approval-card button.approve").dblclick()
    expect(page.locator("#status-chip")).to_have_text("Completed", timeout=60_000)
    v = wait_for(stack, case_id, {"completed"}, timeout=10)
    assert v["state"]["decision"]["decision"] == "approve" and v["state"]["ignored_decisions"] == []
    data = orders(stack, case_id)
    assert len(data["orders"]) == 1 and len(data["attempts"]) == 1
    assert order_sites(stack, case_id) == {"st-louis": 1, "tulsa": 0}


def test_a04_duplicate_and_conflicting_signals_to_open_case(stack):
    case = open_case(stack, FEATURED)
    v = wait_for(stack, case["case_id"], {"awaiting_approval"}, timeout=60)
    case_id, pid = v["case_id"], v["state"]["proposal"]["proposal_id"]

    # Hold the Worker so every Signal is waiting when the Workflow next runs.
    assert stack.script("worker-stop.sh").returncode == 0
    try:
        signal(case_id, {"proposal_id": pid, "decision": "approve", "decision_id": f"{case_id}:{pid}"})
        signal(case_id, {"proposal_id": pid, "decision": "approve", "decision_id": f"{case_id}:{pid}"})
        signal(case_id, {"proposal_id": pid, "decision": "reject", "decision_id": f"{case_id}:{pid}:other"})
        signal(case_id, {"proposal_id": "prop-000000000000", "decision": "approve", "decision_id": f"{case_id}:stale"})
    finally:
        started = stack.script("worker-start.sh")
        assert started.returncode == 0, started.stderr + started.stdout

    done = wait_for(stack, case_id, {"completed", "rejected", "error"}, timeout=60)
    assert done["status"] == "completed"
    assert done["state"]["decision"]["decision"] == "approve" and done["state"]["decision"]["applied"] is True
    assert len(done["state"]["ignored_decisions"]) == 3
    assert all(d["ignored_because"] for d in done["state"]["ignored_decisions"])
    data = orders(stack, case_id)
    assert len(data["orders"]) == 1 and len(data["attempts"]) == 1
    assert order_sites(stack, case_id) == {"st-louis": 1, "tulsa": 0}


def test_a04_concurrent_starts_and_approvals_over_http(stack):
    token = "e2e-dup-" + uuid.uuid4().hex
    body = {"submit_token": token, "request_text": FEATURED, "faults": NO_FAULTS}
    with ThreadPoolExecutor(4) as pool:
        starts = list(pool.map(lambda _: httpx.post(f"{stack.web}/api/cases", json=body, timeout=20), range(4)))
    assert {r.status_code for r in starts} == {200}
    assert len({(r.json()["case_id"], r.json()["run_id"]) for r in starts}) == 1
    case_id = starts[0].json()["case_id"]
    assert case_ids(stack).count(case_id) == 1

    v = wait_for(stack, case_id, {"awaiting_approval"}, timeout=60)
    pid = v["state"]["proposal"]["proposal_id"]
    with ThreadPoolExecutor(3) as pool:
        approvals = list(pool.map(lambda _: decide(stack, case_id, pid, "approve"), range(3)))
    assert {r.status_code for r in approvals} == {200}
    assert decide(stack, case_id, pid, "reject").status_code == 409
    wait_for(stack, case_id, {"completed"}, timeout=60)
    data = orders(stack, case_id)
    assert len(data["orders"]) == 1 and len(data["attempts"]) == 1
