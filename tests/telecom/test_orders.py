import os
import socket
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from fastapi.testclient import TestClient

from services.telecom.app import create_app
from services.telecom.store import TelecomStore
from shared.config import PROJECT_ROOT
from shared.fixtures import SITES

STL = SITES["st-louis"]


@pytest.fixture
def store(tmp_path):
    return TelecomStore(tmp_path / "telecom.sqlite3")


@pytest.fixture
def client(store):
    return TestClient(create_app(store))


def order(case_id="case-1", site="st-louis", proposal_id="prop-1", new_mbps=1000):
    return {
        "case_id": case_id,
        "site": site,
        "proposal_id": proposal_id,
        "service_id": SITES[site].service_id,
        "old_mbps": SITES[site].subscribed_mbps,
        "new_mbps": new_mbps,
    }


def post(client, body, attempt=1):
    return client.post("/orders", json=body, headers={"X-Activity-Id": "submit-1", "X-Activity-Attempt": str(attempt)})


def test_fault_off_one_submission_one_order(client):
    r = post(client, order())
    assert r.status_code == 201
    receipt = r.json()["receipt"]
    assert receipt["receipt_id"].startswith("ORD-")
    assert (receipt["service_id"], receipt["old_mbps"], receipt["new_mbps"]) == (STL.service_id, 50, 1000)
    data = client.get("/cases/case-1/orders").json()
    assert data["order_counts"] == {"st-louis": 1}
    assert len(data["attempts"]) == 1 and data["attempts"][0]["outcome"] == "created"


def test_lost_response_off_by_default(client):
    assert client.get("/cases/case-new/faults").json()["faults"]["lost_order_response"] is False


def test_identical_repeat_returns_original_receipt(client):
    first = post(client, order()).json()["receipt"]
    r = post(client, order(), attempt=2)
    assert r.status_code == 200 and r.json()["outcome"] == "replayed"
    assert r.json()["receipt"] == first
    assert client.get("/cases/case-1/orders").json()["order_counts"] == {"st-louis": 1}


def test_conflicting_repeat_is_rejected(client):
    post(client, order())
    r = post(client, order(new_mbps=2000), attempt=2)
    assert r.status_code == 409 and r.json()["error"] == "order_conflict"
    data = client.get("/cases/case-1/orders").json()
    assert data["order_counts"] == {"st-louis": 1}
    assert data["orders"][0]["new_mbps"] == 1000
    assert [a["outcome"] for a in data["attempts"]] == ["created", "conflict"]


def test_database_uniqueness_constraint(store):
    conn = sqlite3.connect(store.db_path)
    conn.execute(
        "INSERT INTO orders (receipt_id, order_key, case_id, site, proposal_id, contents_json, created_at) "
        "VALUES ('R1', 'k', 'c', 'st-louis', 'p', '{}', 'now')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO orders (receipt_id, order_key, case_id, site, proposal_id, contents_json, created_at) "
            "VALUES ('R2', 'k2', 'c', 'st-louis', 'p', '{}', 'now')"
        )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO orders (receipt_id, order_key, case_id, site, proposal_id, contents_json, created_at) "
            "VALUES ('R3', 'k', 'c2', 'tulsa', 'p2', '{}', 'now')"
        )
    conn.close()


def test_lost_response_commits_then_errors_once_then_replays(client):
    client.put("/cases/case-lost/faults", json={"lost_order_response": True, "st_louis_current_speed": False})
    first = post(client, order(case_id="case-lost"), attempt=1)
    assert first.status_code == 503
    assert first.json()["error"] == "lost_order_response"
    # The order was committed before the error was returned.
    data = client.get("/cases/case-lost/orders").json()
    assert data["order_counts"] == {"st-louis": 1}
    committed_receipt = data["orders"][0]["receipt_id"]

    second = post(client, order(case_id="case-lost"), attempt=2)
    assert second.status_code == 200 and second.json()["outcome"] == "replayed"
    assert second.json()["receipt"]["receipt_id"] == committed_receipt
    assert second.json()["order_key"] == first.json()["order_key"]

    data = client.get("/cases/case-lost/orders").json()
    assert data["order_counts"] == {"st-louis": 1}
    attempts = data["attempts"]
    assert [a["outcome"] for a in attempts] == ["committed_response_lost", "replayed"]
    assert [a["attempt_number"] for a in attempts] == [1, 2]
    assert [a["activity_attempt"] for a in attempts] == [1, 2]
    assert {a["receipt_id"] for a in attempts} == {committed_receipt}
    assert {a["order_key"] for a in attempts} == {"case-lost:st-louis:prop-1"}
    assert all(a["case_id"] == "case-lost" and a["observed_at"].endswith("Z") for a in attempts)


def test_lost_response_scoped_to_case(client):
    client.put("/cases/case-l1/faults", json={"lost_order_response": True})
    assert post(client, order(case_id="case-l1")).status_code == 503
    assert post(client, order(case_id="case-l2")).status_code == 201


def test_lost_response_fires_once_per_case_and_site(client):
    client.put("/cases/case-l3/faults", json={"lost_order_response": True})
    assert post(client, order(case_id="case-l3", site="st-louis")).status_code == 503
    assert post(client, order(case_id="case-l3", site="st-louis")).status_code == 200
    assert post(client, order(case_id="case-l3", site="tulsa", new_mbps=100)).status_code == 503
    assert post(client, order(case_id="case-l3", site="tulsa", new_mbps=100)).status_code == 200


def test_order_and_fault_state_are_one_transaction(store, monkeypatch):
    client = TestClient(create_app(store), raise_server_exceptions=False)
    client.put("/cases/case-t/faults", json={"lost_order_response": True})

    def boom(*args, **kwargs):
        raise RuntimeError("simulated crash after the order insert")

    monkeypatch.setattr(store, "get_faults", boom)
    assert post(client, order(case_id="case-t")).status_code == 500
    monkeypatch.undo()
    conn = sqlite3.connect(store.db_path)
    assert conn.execute("SELECT COUNT(*) FROM orders WHERE case_id = 'case-t'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM order_fault_state WHERE case_id = 'case-t'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM order_attempts WHERE case_id = 'case-t'").fetchone()[0] == 0
    conn.close()
    # A clean retry still gets the one-time lost response, then the receipt.
    assert post(client, order(case_id="case-t")).status_code == 503
    assert post(client, order(case_id="case-t")).status_code == 200


def test_attempts_and_orders_stored_separately(store, client):
    post(client, order())
    post(client, order(), attempt=2)
    conn = sqlite3.connect(store.db_path)
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM order_attempts").fetchone()[0] == 2
    conn.close()


def test_concurrent_identical_submissions_create_one_order(client):
    with ThreadPoolExecutor(max_workers=8) as pool:
        statuses = list(pool.map(lambda n: post(client, order(case_id="case-c"), attempt=n).status_code, range(1, 9)))
    assert sorted(statuses) == [200] * 7 + [201]
    assert client.get("/cases/case-c/orders").json()["order_counts"] == {"st-louis": 1}


def test_order_does_not_change_subscribed_speed(client):
    client.put("/cases/case-sub/faults", json={"st_louis_current_speed": False})
    assert post(client, order(case_id="case-sub")).status_code == 201
    r = client.get(
        "/inventory/sites/st-louis/current-service-speed",
        headers={"X-Case-Id": "case-sub", "X-Activity-Id": "a", "X-Activity-Attempt": "1"},
    )
    assert r.status_code == 200 and r.json()["value"] == 50


@pytest.mark.parametrize(
    "mutate,status",
    [
        (lambda b: b.update(site="springfield"), 404),
        (lambda b: b.update(service_id="SVC-WRONG"), 422),
        (lambda b: b.pop("proposal_id"), 422),
        (lambda b: b.update(new_mbps="fast"), 422),
    ],
)
def test_invalid_orders_are_permanent_errors(client, mutate, status):
    body = order()
    mutate(body)
    r = post(client, body)
    assert r.status_code == status
    assert client.get("/cases/case-1/orders").json()["orders"] == []


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_order_endpoint_served_by_telecom_process(tmp_path):
    port = _free_port()
    env = {**os.environ, "DATA_DIR": str(tmp_path), "TELECOM_API_PORT": str(port)}
    proc = subprocess.Popen(
        [sys.executable, "-m", "services.telecom"], cwd=PROJECT_ROOT, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        base = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 15
        while True:
            try:
                if httpx.get(f"{base}/health", timeout=1).status_code == 200:
                    break
            except httpx.TransportError:
                pass
            assert proc.poll() is None and time.monotonic() < deadline
            time.sleep(0.1)
        with httpx.Client(base_url=base, timeout=5) as http:
            http.put("/cases/case-p/faults", json={"lost_order_response": True})
            assert http.post("/orders", json=order(case_id="case-p")).status_code == 503
            r = http.post("/orders", json=order(case_id="case-p"))
            assert r.status_code == 200
            assert http.get("/cases/case-p/orders").json()["order_counts"] == {"st-louis": 1}
    finally:
        proc.terminate()
        proc.wait(timeout=10)
