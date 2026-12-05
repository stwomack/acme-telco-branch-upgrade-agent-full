"""Web app case lifecycle over HTTP, with a real Worker process."""

from __future__ import annotations

import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.store import CaseStore
from shared.config import load_settings
from shared.modes import DEFAULT_LIVE_MODEL, resolve_model
from tests.app.conftest import Stack

FEATURED = (
    "My customer wants 1 Gbps at their St. Louis and Tulsa branches. Which sites can we upgrade "
    "using their existing equipment? Prepare the eligible orders for my review."
)
NO_FAULTS = {"st_louis_current_speed": False, "tulsa_router_capacity": False, "lost_order_response": False}


def token() -> str:
    return "tok-" + uuid.uuid4().hex


def poll(stack: Stack, case_id: str, pred, timeout: float = 60) -> dict:
    deadline = time.monotonic() + timeout
    view = None
    while time.monotonic() < deadline:
        view = httpx.get(f"{stack.web_url}/api/cases/{case_id}", timeout=5).json()
        if pred(view):
            return view
        time.sleep(0.3)
    raise AssertionError(f"condition not met for {case_id}: {view and view.get('status')}")


def start(stack: Stack, tok: str, text: str = FEATURED, faults: dict | None = None) -> httpx.Response:
    return httpx.post(f"{stack.web_url}/api/cases", json={"submit_token": tok, "request_text": text,
                                                          "faults": faults if faults is not None else NO_FAULTS}, timeout=15)


def test_web_app_drops_openai_key(stack):
    assert httpx.get(f"{stack.web_url}/health", timeout=5).json()["openai_key_in_env"] is False


def test_a4_double_submit_gives_one_case(stack):
    tok = token()
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda _: start(stack, tok), range(4)))
    assert {r.status_code for r in responses} == {200}
    ids = {r.json()["case_id"] for r in responses}
    runs = {r.json()["run_id"] for r in responses}
    assert len(ids) == 1 and len(runs) == 1
    # A later retry of the same request also finds the same case.
    again = start(stack, tok).json()
    assert again["case_id"] in ids and again["run_id"] in runs
    case_ids = [c["case_id"] for c in httpx.get(f"{stack.web_url}/api/cases", timeout=5).json()["cases"]]
    assert case_ids.count(again["case_id"]) == 1


def test_a4_decisions_apply_once_over_http(stack, telecom_api):
    case = start(stack, token()).json()
    case_id = case["case_id"]
    view = poll(stack, case_id, lambda v: v["status"] == "awaiting_approval")
    pid = view["state"]["proposal"]["proposal_id"]
    url = f"{stack.web_url}/api/cases/{case_id}/decision"
    with ThreadPoolExecutor(max_workers=3) as pool:
        approvals = list(pool.map(lambda _: httpx.post(url, json={"proposal_id": pid, "decision": "approve"}, timeout=15), range(3)))
    assert {r.status_code for r in approvals} == {200}
    conflict = httpx.post(url, json={"proposal_id": pid, "decision": "reject"}, timeout=15)
    assert conflict.status_code == 409
    stale = httpx.post(url, json={"proposal_id": "prop-000000000000", "decision": "approve"}, timeout=15)
    assert stale.status_code == 409
    view = poll(stack, case_id, lambda v: v["status"] == "completed")
    assert view["order_count"] == 1 and view["decision_status"] == "processed"
    assert telecom_api.orders(case_id)["order_counts"] == {"st-louis": 1}
    attempts = httpx.get(f"{stack.web_url}/api/cases/{case_id}/attempts", timeout=5).json()
    assert len(attempts["inventory"]) == 6
    assert attempts["orders"]["order_counts"] == {"st-louis": 1}


def test_case_view_links_and_model(stack):
    case = start(stack, token(), text="Tulsa only at 100 Mbps").json()
    case_id = case["case_id"]
    assert case["case_url"] == f"/cases/{case_id}"
    assert case["temporal_ui_url"] == f"http://localhost:8233/namespaces/default/workflows/{case_id}/{case['run_id']}"
    assert case["mode"] == "rehearsal" and case["mode_label"] == "Scripted rehearsal"
    assert case["model"] == "scripted-rehearsal"
    # The page address survives a refresh.
    page = httpx.get(f"{stack.web_url}{case['case_url']}", timeout=5)
    assert page.status_code == 200 and "text/html" in page.headers["content-type"]
    view = poll(stack, case_id, lambda v: v["status"] == "awaiting_approval")
    assert view["state"]["model"] == "scripted-rehearsal"
    assert view["state"]["proposal"]["lines"][0]["new_mbps"] == 100


def test_config(stack):
    cfg = httpx.get(f"{stack.web_url}/api/config", timeout=5).json()
    assert cfg["mode"] == "rehearsal" and cfg["temporal_connected"] is True
    assert cfg["temporal_ui_base_url"] == "http://localhost:8233" and cfg["temporal_namespace"] == "default"
    assert cfg["crash_command"] == "./scripts/worker-crash.sh"
    assert cfg["default_faults"]["st_louis_current_speed"] is True


def test_worker_status_without_queries(stack):
    status = httpx.get(f"{stack.web_url}/api/worker-status", timeout=5).json()
    assert status["online"] is True and status["mode"] == "rehearsal" and status["mode_mismatch"] is False
    stack.stop_worker()
    t0 = time.monotonic()
    status = httpx.get(f"{stack.web_url}/api/worker-status", timeout=5).json()
    assert status["online"] is False and time.monotonic() - t0 < 3
    assert status["restart_command"] == "./scripts/worker-start.sh"
    stack.start_worker()
    assert httpx.get(f"{stack.web_url}/api/worker-status", timeout=5).json()["online"] is True


def test_invalid_start_requests(stack):
    assert httpx.post(f"{stack.web_url}/api/cases", json={"submit_token": "short", "request_text": "x"}, timeout=5).status_code == 422
    assert httpx.post(f"{stack.web_url}/api/cases", json={"submit_token": token(), "request_text": " "}, timeout=5).status_code == 422
    assert httpx.get(f"{stack.web_url}/api/cases/nope", timeout=5).status_code == 404


def test_unreachable_temporal_is_reported(tmp_path, monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "rehearsal")
    settings = load_settings({"DATA_DIR": str(tmp_path), "TEMPORAL_ADDRESS": "127.0.0.1:1"})
    with TestClient(create_app(settings, CaseStore(tmp_path / "web.sqlite3"))) as client:
        r = client.post("/api/cases", json={"submit_token": token(), "request_text": FEATURED})
        assert r.status_code == 503 and "127.0.0.1:1" in r.json()["error"]
        assert r.json()["case"]["start_error"]


def test_model_resolution():
    assert resolve_model("rehearsal", {"OPENAI_MODEL": "x"}) == "scripted-rehearsal"
    assert resolve_model("live", {}) == DEFAULT_LIVE_MODEL
    assert resolve_model("live", {"OPENAI_MODEL": "gpt-test"}) == "gpt-test"


def test_test_options_refused_without_flag(tmp_path, monkeypatch):
    monkeypatch.delenv("APP_ENABLE_TEST_OPTIONS", raising=False)
    settings = load_settings({"DATA_DIR": str(tmp_path), "TEMPORAL_ADDRESS": "127.0.0.1:1"})
    with TestClient(create_app(settings, CaseStore(tmp_path / "web.sqlite3"))) as client:
        r = client.post("/api/cases", json={"submit_token": token(), "request_text": FEATURED, "test_behaviors": {"repeat_tool": 3}})
        assert r.status_code == 422


@pytest.mark.parametrize("path", ["/", "/cases/anything"])
def test_pages_served(stack, path):
    assert httpx.get(f"{stack.web_url}{path}", timeout=5).status_code == 200
