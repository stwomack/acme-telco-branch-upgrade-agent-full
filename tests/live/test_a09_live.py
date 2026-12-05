"""A9: the same Workflow against the real OpenAI API.

The main request and a paraphrase of the Tulsa-only request run through the live
provider. Assertions are about valid tool calls and business outcomes, not call
order or wording. The run is recorded to test-results/a09-live.json with the model
ID, installed integration versions, Workflow and Run IDs, Activity types from
history, tool results and outcomes. The key must not appear in any of it."""

from __future__ import annotations

import asyncio
import importlib.metadata as md
import json
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import httpx
import pytest
from temporalio.client import Client

from shared.config import PROJECT_ROOT, load_settings
from tests.support import free_port

TOOLS = {"get_current_service_speed", "get_circuit_capacity", "get_router_capacity"}
MODEL_ACTIVITY = "invoke_model_activity"
NO_FAULTS = {"st_louis_current_speed": False, "tulsa_router_capacity": False, "lost_order_response": False}
MAIN = "My customer wants 1 Gbps at their St. Louis and Tulsa branches. Which sites can we upgrade using their existing equipment? Prepare the eligible orders for my review."
TULSA_PARAPHRASE = "Could you see whether just the Tulsa office can move up to 100 megabits on the gear it has today? If it fits, line up the order for me."
STOPPED = {"awaiting_approval", "completed", "rejected", "blocked", "needs_clarification", "error"}
RECORD: dict = {"cases": []}


def run_async(coro):
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(asyncio.run, coro).result()


async def _history(case_id: str) -> dict:
    s = load_settings(os.environ)
    client = await Client.connect(s.temporal_address, namespace=s.temporal_namespace)
    handle = client.get_workflow_handle(case_id)
    hist = await handle.fetch_history()
    scheduled, counts = {}, {}
    for e in hist.events:
        if e.HasField("activity_task_scheduled_event_attributes"):
            name = e.activity_task_scheduled_event_attributes.activity_type.name
            scheduled[e.event_id] = name
            counts[name] = counts.get(name, 0) + 1
    desc = await handle.describe()
    return {"run_id": desc.run_id, "status": desc.status.name, "activity_counts": counts, "json": hist.to_json()}


def start_case(stack, text: str) -> str:
    r = httpx.post(f"{stack.web}/api/cases", json={"submit_token": "live-" + os.urandom(8).hex(), "request_text": text,
                                                     "faults": NO_FAULTS}, timeout=20)
    assert r.status_code == 200, r.text
    return r.json()["case_id"]


def wait(stack, case_id: str, statuses: set[str], timeout: float = 240) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        v = httpx.get(f"{stack.web}/api/cases/{case_id}", timeout=5).json()
        if v["status"] in statuses:
            if v["status"] == "error":
                pytest.fail(f"live case {case_id} stopped with a provider or agent error: {v['state'].get('reason')}")
            return v
        assert time.monotonic() < deadline, f"live case still {v['status']} after {timeout} s"
        time.sleep(1)


def approve(stack, v: dict) -> dict:
    r = httpx.post(f"{stack.web}/api/cases/{v['case_id']}/decision",
                   json={"proposal_id": v["state"]["proposal"]["proposal_id"], "decision": "approve"}, timeout=15)
    assert r.status_code == 200, r.text
    return wait(stack, v["case_id"], {"completed", "error"}, timeout=60)


def assert_valid_tool_calls(v: dict, sites: set[str]) -> None:
    calls = v["state"]["tool_calls"]
    assert calls, "the model made no tool call"
    assert {c["tool"] for c in calls} <= TOOLS
    assert v["state"]["rejected_tool_calls"] == [], v["state"]["rejected_tool_calls"]
    evidence = v["state"]["evidence"]
    assert {e["site"] for e in evidence} == sites
    assert all(e["status"] == "ok" for e in evidence), evidence


def record_case(stack, label: str, v: dict, started: float, first_stop: float) -> dict:
    h = run_async(_history(v["case_id"]))
    orders = httpx.get(f"{stack.telecom}/cases/{v['case_id']}/orders", timeout=5).json()
    entry = {
        "label": label,
        "request_text": v["request_text"],
        "model": v["model"],
        "mode_label": v["mode_label"],
        "workflow_id": v["case_id"],
        "run_id": h["run_id"],
        "temporal_status": h["status"],
        "activity_counts": h["activity_counts"],
        "interpretation": v["state"]["interpretation"],
        "tool_calls": v["state"]["tool_calls"],
        "tool_results": [{k: e[k] for k in ("tool", "site", "lookup", "status", "value", "unit")} for e in v["state"]["evidence"]],
        "decisions": [{k: d[k] for k in ("site", "outcome", "limiting_component", "limiting_mbps")} for d in v["state"]["decisions"]],
        "model_calls": v["state"]["model_calls"],
        "final_status": v["status"],
        "orders": [{k: o[k] for k in ("receipt_id", "site", "service_id", "old_mbps", "new_mbps")} for o in orders["orders"]],
        "seconds_to_proposal": round(first_stop - started, 1),
        "history_json_bytes": len(h["json"]),
    }
    RECORD["cases"].append(entry)
    RECORD.setdefault("_history_texts", []).append(h["json"])
    return entry


def test_a09_live_main_request(live_stack):
    t0 = time.monotonic()
    case_id = start_case(live_stack, MAIN)
    v = wait(live_stack, case_id, STOPPED)
    t1 = time.monotonic()
    assert v["mode_label"] == "Live OpenAI" and v["mode"] == "live"
    assert v["status"] == "awaiting_approval", (v["status"], v["state"].get("reason"))
    assert sorted(v["state"]["check"]["sites"]) == ["st-louis", "tulsa"]
    assert v["state"]["check"]["requested_mbps"] == 1000
    assert_valid_tool_calls(v, {"st-louis", "tulsa"})
    values = {(e["site"], e["lookup"]): e["value"] for e in v["state"]["evidence"]}
    assert values[("st-louis", "current_service_speed")] == 50 and values[("tulsa", "router_capacity")] == 100
    assert v["state"]["proposal"]["lines"] == [
        {"site": "st-louis", "site_name": "St. Louis", "service_id": "SVC-STL-40917", "old_mbps": 50, "new_mbps": 1000}]
    outcomes = {d["site"]: (d["outcome"], d["limiting_component"]) for d in v["state"]["decisions"]}
    assert outcomes == {"st-louis": ("eligible", None), "tulsa": ("blocked", "router")}
    done = approve(live_stack, v)
    assert done["status"] == "completed"
    entry = record_case(live_stack, "main request", done, t0, t1)
    assert entry["activity_counts"][MODEL_ACTIVITY] >= 2
    assert set(entry["activity_counts"]) >= TOOLS | {MODEL_ACTIVITY, "submit_order"}
    assert [(o["site"], o["old_mbps"], o["new_mbps"]) for o in entry["orders"]] == [("st-louis", 50, 1000)]


def test_a09_live_tulsa_only_paraphrase(live_stack):
    t0 = time.monotonic()
    case_id = start_case(live_stack, TULSA_PARAPHRASE)
    v = wait(live_stack, case_id, STOPPED)
    t1 = time.monotonic()
    assert v["status"] == "awaiting_approval", (v["status"], v["state"].get("reason"))
    assert v["state"]["check"]["sites"] == ["tulsa"] and v["state"]["check"]["requested_mbps"] == 100
    assert_valid_tool_calls(v, {"tulsa"})
    attempts = httpx.get(f"{live_stack.telecom}/cases/{case_id}/inventory-attempts", timeout=5).json()["attempts"]
    assert {a["site"] for a in attempts} == {"tulsa"}  # only Tulsa was queried
    assert v["state"]["proposal"]["lines"] == [
        {"site": "tulsa", "site_name": "Tulsa", "service_id": "SVC-TUL-52803", "old_mbps": 50, "new_mbps": 100}]
    done = approve(live_stack, v)
    assert done["status"] == "completed"
    entry = record_case(live_stack, "Tulsa-only paraphrase", done, t0, t1)
    assert [(o["site"], o["old_mbps"], o["new_mbps"]) for o in entry["orders"]] == [("tulsa", 50, 100)]


def test_a09_key_never_leaves_the_worker(live_stack, openai_key):
    key = openai_key
    assert len(RECORD["cases"]) == 2, "run the two live cases first"
    for text in RECORD.pop("_history_texts"):
        assert key not in text  # Workflow inputs and history
    for log in (live_stack.data_dir / "logs").glob("*.log"):
        assert key not in log.read_text(errors="replace"), log.name
    for db in live_stack.data_dir.glob("*.sqlite3*"):
        assert key.encode() not in db.read_bytes(), db.name
    web = httpx.get(f"{live_stack.web}/health", timeout=5).json()
    assert web["openai_key_in_env"] is False
    for path in ["/", "/api/config", "/api/cases", f"/api/cases/{RECORD['cases'][0]['workflow_id']}",
                 f"/api/cases/{RECORD['cases'][0]['workflow_id']}/attempts", "/static/app.js"]:
        assert key not in httpx.get(f"{live_stack.web}{path}", timeout=5).text, path

    RECORD.update({
        "test": "tests/live/test_a09_live.py",
        "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "model": RECORD["cases"][0]["model"],
        "versions": {p: md.version(p) for p in ("temporalio", "temporalio-openai-agents", "openai-agents", "openai")},
        "model_activity": MODEL_ACTIVITY,
        "inventory_tool_activities": sorted(TOOLS),
        "key_checks": "not found in Workflow history, logs, SQLite files, web app responses or this record; web app process env has no key",
    })
    text = json.dumps(RECORD, indent=2) + "\n"
    assert key not in text
    out = PROJECT_ROOT / "test-results"
    out.mkdir(exist_ok=True)
    (out / "a09-live.json").write_text(text)


def test_a09_start_refuses_unavailable_model(tmp_path, openai_key):
    data = tmp_path / "data"
    env = {**os.environ, "DATA_DIR": str(data), "WEB_PORT": str(free_port()), "TELECOM_API_PORT": str(free_port()),
           "WORKER_STATUS_PORT": str(free_port()), "OPENAI_MODEL": "no-such-model-a09", "OPENAI_API_KEY": openai_key}
    r = subprocess.run([str(PROJECT_ROOT / "scripts" / "start.sh"), "--live"], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode != 0
    assert "model no-such-model-a09 is not available to this key" in r.stderr
    assert not (data / "run").exists() or not list((data / "run").glob("*.json"))
    assert openai_key not in r.stdout + r.stderr


def test_a09_start_reports_rejected_key(tmp_path):
    env = {**os.environ, "DATA_DIR": str(tmp_path / "data"), "OPENAI_API_KEY": "sk-invalid-a09-test-key"}
    r = subprocess.run([str(PROJECT_ROOT / "scripts" / "start.sh"), "--live"], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode != 0 and "OpenAI rejected OPENAI_API_KEY (HTTP 401)" in r.stderr
