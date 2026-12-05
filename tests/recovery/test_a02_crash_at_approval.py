"""A2: the one scripted crash, at the durable approval wait.

The test waits for the visible Awaiting approval state, hard-kills the Worker with
the presenter's script, approves in the browser and refreshes while the Worker is
down, then restarts the Worker and checks that the same execution finishes with
one St. Louis order and nothing repeated. Counts that are compared across the
restart come from Temporal history and the telecom API's attempt log, both of
which outlive the Worker."""

from __future__ import annotations

import asyncio
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import httpx
from playwright.sync_api import expect
from temporalio.client import Client

from shared.config import load_settings

WAIT_MS = 90_000
LOOKUPS = {"get_current_service_speed", "get_circuit_capacity", "get_router_capacity"}
MODEL = "invoke_model_activity"


def temporal(coro_fn, *args):
    """Run an async Temporal client call outside Playwright's sync event loop."""
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(asyncio.run, coro_fn(*args)).result()


async def execution(case_id: str) -> dict:
    settings = load_settings(os.environ)
    client = await Client.connect(settings.temporal_address, namespace=settings.temporal_namespace)
    handle = client.get_workflow_handle(case_id)
    desc = await handle.describe()
    completed: dict[str, int] = {}
    scheduled: dict[int, str] = {}
    signals = 0
    async for event in handle.fetch_history_events():
        if event.HasField("activity_task_scheduled_event_attributes"):
            scheduled[event.event_id] = event.activity_task_scheduled_event_attributes.activity_type.name
        elif event.HasField("activity_task_completed_event_attributes"):
            name = scheduled[event.activity_task_completed_event_attributes.scheduled_event_id]
            completed[name] = completed.get(name, 0) + 1
        elif event.HasField("workflow_execution_signaled_event_attributes"):
            signals += 1
    return {"run_id": desc.run_id, "status": desc.status.name, "completed": completed, "signals": signals}


def lookup_and_model_counts(ex: dict) -> dict:
    return {k: v for k, v in ex["completed"].items() if k in LOOKUPS or k == MODEL}


def telecom(stack, path: str) -> dict:
    r = httpx.get(f"{stack.telecom}{path}", timeout=5)
    r.raise_for_status()
    return r.json()


def alive(pid: int) -> bool:
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(out) and not out.startswith("Z")


def test_a02_crash_at_approval(stack, page):
    featured = httpx.get(f"{stack.web}/api/config", timeout=5).json()["featured_request"]
    page.goto(stack.web + "/")
    expect(page.locator("#input")).to_have_value(featured)
    expect(page.locator("#fault-stl")).to_be_checked()
    page.click("#send")
    page.wait_for_url("**/cases/*")
    case_id = page.url.rsplit("/", 1)[1]

    # Cue: the visible Awaiting approval state, every lookup finished, zero orders.
    expect(page.locator("#status-chip")).to_have_text("Awaiting approval", timeout=WAIT_MS)
    expect(page.locator(".approval-card .conf-args .line")).to_have_count(1)
    expect(page.locator(".progress-card .stage.active")).to_have_count(0)
    expect(page.locator(".progress-card .title")).to_contain_text("Inventory lookups finished")
    expect(page.locator("#orders-before")).to_have_text("0")

    before = temporal(execution, case_id)
    before_counts = lookup_and_model_counts(before)
    assert before_counts[MODEL] >= 1 and set(before_counts) >= LOOKUPS, before_counts
    inventory_before = telecom(stack, f"/cases/{case_id}/inventory-attempts")["attempts"]
    stl_speed = [a for a in inventory_before if a["site"] == "st-louis" and a["lookup"] == "current_service_speed"]
    assert [a["http_status"] for a in stl_speed] == [503, 503, 503, 503, 200]
    assert telecom(stack, f"/cases/{case_id}/orders")["orders"] == []

    # The presenter's crash script: verified identity, SIGKILL, confirmed gone.
    worker_pid = stack.pid("worker")
    crash_at = datetime.now(timezone.utc)
    crash = stack.script("worker-crash.sh")
    assert crash.returncode == 0, crash.stderr + crash.stdout
    assert f"sent SIGKILL to PID {worker_pid}" in crash.stdout
    assert not alive(worker_pid)
    assert httpx.get(f"{stack.web}/api/worker-status", timeout=5).json()["online"] is False
    assert httpx.get(f"{stack.web}/health", timeout=5).status_code == 200
    assert httpx.get(f"{stack.telecom}/health", timeout=5).status_code == 200
    assert temporal(execution, case_id)["status"] == "RUNNING"  # Temporal still answers

    # The page sees the Worker go offline and offers the restart command.
    page.click("#controls-toggle")
    expect(page.locator("#worker-state")).to_have_text("Offline", timeout=10_000)
    expect(page.locator("#restart-row")).to_be_visible()
    expect(page.locator("#crash-row")).to_be_hidden()
    page.keyboard.press("Escape")

    # Approve while the Worker is down, then refresh.
    expect(page.locator(".approval-card button.approve")).to_be_enabled()
    page.locator(".approval-card button.approve").click()
    expect(page.locator("#decision-banner")).to_contain_text("Approval received by Temporal")
    page.reload()
    expect(page.locator("#decision-banner")).to_contain_text("Approval received by Temporal")
    expect(page.locator("#approval-order-count")).to_have_text("0")
    expect(page.locator("#status-chip")).to_have_text("Awaiting approval")
    expect(page.locator(".receipt-card")).to_have_count(0)
    page.wait_for_timeout(3000)  # nothing moves without a Worker
    orders_down = telecom(stack, f"/cases/{case_id}/orders")
    assert orders_down["orders"] == [] and orders_down["attempts"] == []
    down = temporal(execution, case_id)
    assert down["run_id"] == before["run_id"] and down["signals"] == 1
    assert lookup_and_model_counts(down) == before_counts

    # Restart: the same execution processes the decision and submits once.
    restart = stack.script("worker-start.sh")
    assert restart.returncode == 0, restart.stderr + restart.stdout
    expect(page.locator("#status-chip")).to_have_text("Completed", timeout=WAIT_MS)
    expect(page.locator(".receipt-card")).to_be_visible()
    expect(page.locator("#decision-banner")).to_contain_text("Approved")

    after = temporal(execution, case_id)
    assert after["run_id"] == before["run_id"]
    assert after["status"] == "COMPLETED"
    assert after["signals"] == 1
    assert lookup_and_model_counts(after) == before_counts

    view = httpx.get(f"{stack.web}/api/cases/{case_id}", timeout=5).json()
    assert view["run_id"] == before["run_id"]
    assert view["state"]["decision"]["applied"] is True and view["state"]["decision"]["decision"] == "approve"
    assert view["state"]["ignored_decisions"] == []

    inventory_after = telecom(stack, f"/cases/{case_id}/inventory-attempts")["attempts"]
    assert inventory_after == inventory_before
    # Every lookup retry happened with the Worker online.
    assert all(datetime.fromisoformat(a["observed_at"]) < crash_at for a in inventory_after)

    orders = telecom(stack, f"/cases/{case_id}/orders")
    by_site = [o["site"] for o in orders["orders"]]
    assert by_site.count("st-louis") == 1 and by_site.count("tulsa") == 0
    assert orders["orders"][0]["service_id"] == "SVC-STL-40917"
    expect(page.locator(".receipt-card")).to_contain_text(orders["orders"][0]["receipt_id"])
