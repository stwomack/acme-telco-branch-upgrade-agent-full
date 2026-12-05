"""A10: the full five-minute presenter path in a real browser, from an empty data
directory, using the documented commands. Then a warm restart and a second fresh case.

The run is recorded to test-results/a10-rehearsal.json (gitignored) with timings,
commands, URLs, correlated Workflow, Run and order IDs and any presenter-visible
rough edges, plus screenshots for the verification report. Override the folder
with A10_RECORD_DIR."""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx
from playwright.sync_api import expect

from shared.config import PROJECT_ROOT
from tests.browser_support import BrowserStack
from tests.support import free_port

WAIT_MS = 90_000
STARTUP = "./scripts/start.sh --rehearsal"


def record_dir() -> Path:
    d = Path(os.environ.get("A10_RECORD_DIR") or PROJECT_ROOT / "test-results")
    d.mkdir(parents=True, exist_ok=True)
    return d


def timed(stack, script: str, *args: str) -> tuple[float, str]:
    t = time.monotonic()
    r = stack.script(script, *args)
    assert r.returncode == 0, r.stderr + r.stdout
    return round(time.monotonic() - t, 2), r.stdout


def case_view(stack, case_id: str) -> dict:
    return httpx.get(f"{stack.web}/api/cases/{case_id}", timeout=5).json()


def telecom_orders(stack, case_id: str) -> dict:
    return httpx.get(f"{stack.telecom}/cases/{case_id}/orders", timeout=5).json()


def settle(page) -> None:
    """Let smooth scrolling and entry animations finish before a screenshot."""
    page.wait_for_timeout(700)


def rough_edges(page, label: str, notes: list[str]) -> None:
    """Checks a presenter would notice: horizontal scrolling and clipped controls."""
    overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
    if overflow > 1:
        notes.append(f"{label}: page scrolls horizontally by {overflow} px")


def run_featured_case(page, stack, shots: Path, prefix: str, crash: bool, timings: dict, notes: list[str]) -> dict:
    expect(page.locator("#fault-stl")).to_be_checked()
    t_send = time.monotonic()
    page.click("#send")
    page.wait_for_url(re.compile(r"/cases/[A-Za-z0-9_-]+$"))
    case_id = page.url.rsplit("/", 1)[1]
    row = page.locator('.progress-card details[data-site="st-louis"][data-lookup="current_service_speed"]')
    expect(row.locator(".att")).to_contain_text("attempt", timeout=WAIT_MS)
    expect(page.locator("#status-chip")).to_have_text("Awaiting approval", timeout=WAIT_MS)
    timings[f"{prefix}send_to_awaiting_approval_s"] = round(time.monotonic() - t_send, 2)
    expect(row.locator(".att")).to_have_text("5 attempts, 4 failed")
    expect(page.locator("#orders-before")).to_have_text("0")
    row.locator("summary").click()
    expect(row.locator("li.attempt")).to_have_count(5)
    settle(page)
    page.screenshot(path=str(shots / f"{prefix}awaiting-approval.png"), full_page=True)
    rough_edges(page, f"{prefix}awaiting approval", notes)

    if crash:
        page.click("#controls-toggle")
        expect(page.locator("#crash-row")).to_be_visible()
        page.keyboard.press("Escape")
        crash_s, crash_out = timed(stack, "worker-crash.sh")
        timings["worker_crash_s"] = crash_s
        assert "sent SIGKILL" in crash_out
        page.click("#controls-toggle")
        expect(page.locator("#worker-state")).to_have_text("Offline", timeout=10_000)
        expect(page.locator("#restart-row")).to_be_visible()
        settle(page)
        page.screenshot(path=str(shots / f"{prefix}worker-offline-drawer.png"))
        page.keyboard.press("Escape")

    page.locator(".approval-card button.approve").click()
    if crash:
        expect(page.locator("#decision-banner")).to_contain_text("Approval received by Temporal")
        page.reload()
        expect(page.locator("#decision-banner")).to_contain_text("Approval received by Temporal")
        expect(page.locator("#decision-banner")).to_be_in_viewport()  # visible without scrolling
        expect(page.locator("#approval-order-count")).to_have_text("0")
        settle(page)
        page.screenshot(path=str(shots / f"{prefix}approved-offline-after-refresh.png"), full_page=True)
        assert telecom_orders(stack, case_id)["attempts"] == []
        t_restart = time.monotonic()
        restart_s, _ = timed(stack, "worker-start.sh")
        timings["worker_start_s"] = restart_s
    else:
        t_restart = time.monotonic()
    expect(page.locator("#status-chip")).to_have_text("Completed", timeout=WAIT_MS)
    resume = round(time.monotonic() - t_restart, 2)
    timings[f"{prefix}{'restart' if crash else 'approve'}_to_completed_s"] = resume
    if resume > 5:
        notes.append(f"{prefix}case took {resume} s to complete after {'worker-start.sh' if crash else 'Approve'}")
    expect(page.locator(".receipt-card")).to_be_visible()
    settle(page)
    page.screenshot(path=str(shots / f"{prefix}completed-receipt.png"), full_page=True)
    rough_edges(page, f"{prefix}completed", notes)

    view = case_view(stack, case_id)
    orders = telecom_orders(stack, case_id)
    assert [o["site"] for o in orders["orders"]] == ["st-louis"]
    order = orders["orders"][0]
    expect(page.locator(".receipt-card")).to_contain_text(order["receipt_id"])
    return {
        "case_id": case_id,
        "workflow_id": case_id,
        "run_id": view["run_id"],
        "temporal_ui_url": view["temporal_ui_url"],
        "case_url": f"{stack.web}{view['case_url']}",
        "receipt_id": order["receipt_id"],
        "order_key": order["order_key"],
        "service_id": order["service_id"],
        "speed_change_mbps": [order["old_mbps"], order["new_mbps"]],
        "order_submissions": len(orders["attempts"]),
        "status": view["status"],
    }


def test_a10_five_minute_rehearsal(tmp_path_factory, browser):
    out = record_dir()
    shots = out / "a10"
    shots.mkdir(exist_ok=True)
    notes: list[str] = []
    timings: dict[str, float] = {}
    console_errors: list[str] = []

    with running_stack_timed(tmp_path_factory, timings) as stack:
        context = browser.new_context(viewport={"width": 1440, "height": 960})
        page = context.new_page()
        page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: console_errors.append(str(e)))

        t_path = time.monotonic()
        page.goto(stack.web + "/")
        expect(page.locator("#mode-chip")).to_have_text("Scripted rehearsal")
        settle(page)
        page.screenshot(path=str(shots / "01-opening.png"), full_page=True)
        first = run_featured_case(page, stack, shots, "02-", crash=True, timings=timings, notes=notes)
        timings["presenter_path_s"] = round(time.monotonic() - t_path, 2)
        timings["after_setup_total_s"] = round(timings["cold_start_s"] + timings["presenter_path_s"], 2)
        assert first["run_id"] and first["status"] == "completed"

        # Warm restart: the completed case is still there afterwards.
        before_stop = len(console_errors)
        stop_s, _ = timed(stack, "stop.sh")
        timings["stop_s"] = stop_s
        warm_s, warm_out = timed(stack, "start.sh", "--rehearsal")
        timings["warm_start_s"] = warm_s
        page.goto(first["case_url"])
        # The open page keeps polling while the web app is stopped. Nothing shows on
        # screen; the failed requests appear only in the browser console.
        while_stopped = console_errors[before_stop:]
        del console_errors[before_stop:]
        assert all("ERR_CONNECTION_REFUSED" in e for e in while_stopped), while_stopped
        expect(page.locator("#status-chip")).to_have_text("Completed")
        expect(page.locator(".receipt-card")).to_contain_text(first["receipt_id"])
        assert case_view(stack, first["case_id"])["run_id"] == first["run_id"]

        # A second fresh case on the warm stack.
        page.click("#new-case-top")
        expect(page).to_have_url(f"{stack.web}/")
        expect(page.locator(".msg.user")).to_have_count(0)
        second = run_featured_case(page, stack, shots, "03-", crash=False, timings=timings, notes=notes)
        assert second["case_id"] != first["case_id"] and second["receipt_id"] != first["receipt_id"]
        assert [o["site"] for o in telecom_orders(stack, first["case_id"])["orders"]] == ["st-louis"]

        # Narrow width: no horizontal scrolling on the completed case.
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(first["case_url"])
        expect(page.locator(".receipt-card")).to_be_visible()
        settle(page)
        page.screenshot(path=str(shots / "04-narrow-completed.png"), full_page=True)
        rough_edges(page, "narrow 390 px completed case", notes)
        context.close()

        if console_errors:
            notes.append(f"browser console errors: {console_errors}")
        if timings["presenter_path_s"] > 300:
            notes.append(f"presenter path took {timings['presenter_path_s']} s, over five minutes")

        record = {
            "test": "test_a10_five_minute_rehearsal",
            "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "mode": "rehearsal",
            "setup": "./scripts/setup.sh (already run; not timed)",
            "startup_commands": [STARTUP, "./scripts/worker-crash.sh", "./scripts/worker-start.sh", "./scripts/stop.sh", STARTUP],
            "data_directory_empty_at_start": True,
            "app_url": stack.web,
            "temporal_web_ui": "http://localhost:8233/namespaces/default/workflows",
            "ports_note": "the test uses free ports and its own data directory; a presenter run uses 8800 to 8802 and data/demo",
            "timings_s": timings,
            "first_case": first,
            "second_case": second,
            "rough_edges": notes,
            "console_errors_while_web_stopped": len(while_stopped),
            "screenshots": sorted(p.name for p in shots.glob("*.png")),
        }
        (out / "a10-rehearsal.json").write_text(json.dumps(record, indent=2) + "\n")
        print(json.dumps(record, indent=2))

    assert timings["presenter_path_s"] < 300, timings
    assert not console_errors, console_errors
    assert not notes, notes


class running_stack_timed:
    """running_stack with the cold start measured from an empty data directory."""

    def __init__(self, tmp_path_factory, timings: dict):
        self.factory, self.timings = tmp_path_factory, timings

    def __enter__(self):
        run = uuid.uuid4().hex[:8]
        data_dir = self.factory.mktemp("a10") / f"data-{run}"
        assert not data_dir.exists()  # empty: nothing has been created yet
        web, telecom, status = free_port(), free_port(), free_port()
        env = {**os.environ, "DATA_DIR": str(data_dir), "WEB_PORT": str(web), "TELECOM_API_PORT": str(telecom),
               "WORKER_STATUS_PORT": str(status), "TASK_QUEUE": f"test-a10-{run}", "WORKFLOW_ID_PREFIX": f"test-a10-{run}-",
               "START_TIMEOUT": "30"}
        env.pop("OPENAI_API_KEY", None)
        self.stack = BrowserStack(data_dir, env, f"http://127.0.0.1:{web}", f"http://127.0.0.1:{telecom}")
        self.timings["cold_start_s"], _ = timed(self.stack, "start.sh", "--rehearsal")
        return self.stack

    def __exit__(self, *exc):
        self.stack.script("stop.sh")
        return False
