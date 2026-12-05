import os
import shutil
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from services.telecom.app import create_app
from services.telecom.store import TelecomStore
from shared.config import PROJECT_ROOT
from shared.fixtures import SITES

PATHS = {
    "current_service_speed": "current-service-speed",
    "circuit_capacity": "circuit-capacity",
    "router_capacity": "router-capacity",
}


@pytest.fixture
def store(tmp_path):
    return TelecomStore(tmp_path / "telecom.sqlite3")


@pytest.fixture
def client(store):
    return TestClient(create_app(store, enable_test_switches=True))


def get(client, case_id, site, lookup, attempt=1, activity_id="act-1"):
    return client.get(
        f"/inventory/sites/{site}/{PATHS[lookup]}",
        headers={"X-Case-Id": case_id, "X-Activity-Id": activity_id, "X-Activity-Attempt": str(attempt)},
    )


def no_faults(client, case_id, **extra):
    body = {"st_louis_current_speed": False, "tulsa_router_capacity": False, **extra}
    assert client.put(f"/cases/{case_id}/faults", json=body).status_code == 200


def test_fixtures_in_one_place():
    stl, tul = SITES["st-louis"], SITES["tulsa"]
    assert (stl.subscribed_mbps, stl.circuit_limit_mbps, stl.router_limit_mbps) == (50, 1000, 2000)
    assert (tul.subscribed_mbps, tul.circuit_limit_mbps, tul.router_limit_mbps) == (50, 1000, 100)
    assert stl.service_id and tul.service_id and stl.service_id != tul.service_id


@pytest.mark.parametrize(
    "site,lookup,value",
    [
        ("st-louis", "current_service_speed", 50),
        ("st-louis", "circuit_capacity", 1000),
        ("st-louis", "router_capacity", 2000),
        ("tulsa", "current_service_speed", 50),
        ("tulsa", "circuit_capacity", 1000),
        ("tulsa", "router_capacity", 100),
    ],
)
def test_lookup_values_with_faults_off(client, site, lookup, value):
    no_faults(client, "case-off")
    r = get(client, "case-off", site, lookup)
    assert r.status_code == 200
    body = r.json()
    assert body["value"] == value and body["unit"] == "Mbps"
    assert body["request_number"] == 1
    if lookup == "current_service_speed":
        assert body["service_id"] == SITES[site].service_id


def test_default_faults_are_st_louis_only(client):
    faults = client.get("/cases/case-new/faults").json()["faults"]
    assert faults["st_louis_current_speed"] is True
    assert faults["tulsa_router_capacity"] is False
    assert faults["lost_order_response"] is False


def test_st_louis_fault_four_503_then_200(client):
    client.put("/cases/case-a/faults", json={})  # defaults: St. Louis fault on
    statuses = [get(client, "case-a", "st-louis", "current_service_speed", attempt=n).status_code for n in range(1, 6)]
    assert statuses == [503, 503, 503, 503, 200]
    assert get(client, "case-a", "st-louis", "current_service_speed", attempt=6).status_code == 200
    # Other lookups for the same case are unaffected.
    assert get(client, "case-a", "tulsa", "router_capacity").status_code == 200
    assert get(client, "case-a", "st-louis", "circuit_capacity").status_code == 200


def test_both_faults(client):
    client.put("/cases/case-b/faults", json={"st_louis_current_speed": True, "tulsa_router_capacity": True})
    for site, lookup, value in [("st-louis", "current_service_speed", 50), ("tulsa", "router_capacity", 100)]:
        responses = [get(client, "case-b", site, lookup, attempt=n) for n in range(1, 6)]
        assert [r.status_code for r in responses] == [503, 503, 503, 503, 200]
        assert responses[-1].json()["value"] == value


def test_neither_fault(client):
    no_faults(client, "case-c")
    assert get(client, "case-c", "st-louis", "current_service_speed").status_code == 200
    assert get(client, "case-c", "tulsa", "router_capacity").status_code == 200


def test_counters_isolated_by_case_and_lookup(client):
    client.put("/cases/case-d1/faults", json={"tulsa_router_capacity": True})
    client.put("/cases/case-d2/faults", json={"tulsa_router_capacity": True})
    for n in range(1, 4):
        assert get(client, "case-d1", "tulsa", "router_capacity", attempt=n).status_code == 503
    # A fresh case starts at zero.
    r = get(client, "case-d2", "tulsa", "router_capacity")
    assert r.status_code == 503 and r.json()["request_number"] == 1
    # The St. Louis lookup in case-d1 has its own counter.
    r = get(client, "case-d1", "st-louis", "current_service_speed")
    assert r.json()["request_number"] == 1


def test_attempt_log_records_identifiers(client):
    client.put("/cases/case-e/faults", json={})
    for n in range(1, 6):
        get(client, "case-e", "st-louis", "current_service_speed", attempt=n, activity_id="tool-act-7")
    body = client.get("/cases/case-e/inventory-attempts").json()
    assert body["count"] == 5
    rows = body["attempts"]
    assert [r["http_status"] for r in rows] == [503, 503, 503, 503, 200]
    assert [r["activity_attempt"] for r in rows] == [1, 2, 3, 4, 5]
    assert {r["activity_id"] for r in rows} == {"tool-act-7"}
    assert all(r["case_id"] == "case-e" and r["lookup"] == "current_service_speed" for r in rows)
    assert all(r["observed_at"].endswith("Z") for r in rows)
    assert rows[-1]["value_mbps"] == 50


def test_counters_persist_across_process_restart(tmp_path):
    db = tmp_path / "telecom.sqlite3"
    c1 = TestClient(create_app(TelecomStore(db)))
    c1.put("/cases/case-p/faults", json={})
    for n in range(1, 3):
        get(c1, "case-p", "st-louis", "current_service_speed", attempt=n)
    c2 = TestClient(create_app(TelecomStore(db)))
    r = get(c2, "case-p", "st-louis", "current_service_speed", attempt=3)
    assert r.status_code == 503 and r.json()["request_number"] == 3
    assert c2.get("/cases/case-p/inventory-attempts").json()["count"] == 3


def test_concurrent_requests_keep_counter_and_log_consistent(store):
    client = TestClient(create_app(store))
    client.put("/cases/case-q/faults", json={})
    with ThreadPoolExecutor(max_workers=8) as pool:
        statuses = list(pool.map(lambda n: get(client, "case-q", "st-louis", "current_service_speed", attempt=n).status_code, range(1, 11)))
    assert sorted(statuses) == [200] * 6 + [503] * 4
    rows = client.get("/cases/case-q/inventory-attempts").json()["attempts"]
    assert sorted(r["request_number"] for r in rows) == list(range(1, 11))


def test_unknown_site_is_permanent_not_503(client):
    r = get(client, "case-u", "springfield", "current_service_speed")
    assert r.status_code == 404
    assert r.json()["error"] == "unknown_site"
    assert "Retry-After" not in r.headers


def test_missing_case_id_rejected(client):
    r = client.get("/inventory/sites/tulsa/router-capacity")
    assert r.status_code == 400


def test_unavailable_current_speed_switch(client):
    no_faults(client, "case-s", test_switches={"unavailable_current_speed": ["st-louis"]})
    r = get(client, "case-s", "st-louis", "current_service_speed")
    assert r.status_code == 404 and r.json()["error"] == "record_unavailable"
    assert get(client, "case-s", "tulsa", "current_service_speed").status_code == 200
    # Scoped to the case.
    no_faults(client, "case-s2")
    assert get(client, "case-s2", "st-louis", "current_service_speed").status_code == 200


def test_missing_capacity_switch(client):
    no_faults(client, "case-m", test_switches={"missing_capacity": ["tulsa:router_capacity"]})
    r = get(client, "case-m", "tulsa", "router_capacity")
    assert r.status_code == 404 and r.json()["error"] == "value_missing"
    assert get(client, "case-m", "tulsa", "circuit_capacity").status_code == 200


def test_test_switches_refused_unless_enabled(store):
    client = TestClient(create_app(store, enable_test_switches=False))
    r = client.put("/cases/case-x/faults", json={"test_switches": {"unavailable_current_speed": ["tulsa"]}})
    assert r.status_code == 400


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_runs_as_its_own_process_on_loopback(tmp_path: Path):
    port = _free_port()
    env = {**os.environ, "DATA_DIR": str(tmp_path), "TELECOM_API_PORT": str(port)}
    env.pop("OPENAI_API_KEY", None)
    proc = subprocess.Popen(
        [sys.executable, "-m", "services.telecom"],
        cwd=PROJECT_ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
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
            assert proc.poll() is None, "telecom API exited during startup"
            assert time.monotonic() < deadline, "telecom API did not become ready"
            time.sleep(0.1)
        with httpx.Client(base_url=base, timeout=5) as http:
            http.put("/cases/case-proc/faults", json={})
            statuses = [
                http.get(
                    "/inventory/sites/st-louis/current-service-speed",
                    headers={"X-Case-Id": "case-proc", "X-Activity-Id": "a", "X-Activity-Attempt": str(n)},
                ).status_code
                for n in range(1, 6)
            ]
            assert statuses == [503, 503, 503, 503, 200]
            assert http.get("/cases/case-proc/inventory-attempts").json()["count"] == 5
        assert (tmp_path / "telecom.sqlite3").exists()
        if shutil.which("lsof"):
            listeners = subprocess.run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN"], capture_output=True, text=True).stdout
            assert "127.0.0.1" in listeners and "*:" not in listeners
    finally:
        proc.terminate()
        proc.wait(timeout=10)
