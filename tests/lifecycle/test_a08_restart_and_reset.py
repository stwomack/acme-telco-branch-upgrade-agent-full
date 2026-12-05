"""A8: a full app stop at the approval wait, a test run beside a presenter case, and
the scoped reset with its refusals. Temporal is the presenter's and only inspected."""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx
from temporalio.client import Client

from tests.lifecycle.test_a08_lifecycle import Env, alive, env  # noqa: F401
from tests.support import free_port

FEATURED = "My customer wants 1 Gbps at their St. Louis and Tulsa branches."
NO_FAULTS = {"st_louis_current_speed": False, "tulsa_router_capacity": False, "lost_order_response": False}


def temporal(fn):
    async def go():
        client = await Client.connect("localhost:7233", namespace="default")
        return await fn(client)

    with ThreadPoolExecutor(1) as pool:
        return pool.submit(asyncio.run, go()).result()


def describe(case_id: str):
    async def fn(client):
        handle = client.get_workflow_handle(case_id)
        desc = await handle.describe()
        events = [e async for e in handle.fetch_history_events()]
        return {"run_id": desc.run_id, "status": desc.status.name, "events": len(events)}

    return temporal(fn)


def open_case(e: Env, text: str = FEATURED) -> str:
    r = httpx.post(f"{e.web}/api/cases", json={"submit_token": "a08-" + uuid.uuid4().hex, "request_text": text, "faults": NO_FAULTS}, timeout=20)
    assert r.status_code == 200, r.text
    return r.json()["case_id"]


def wait_status(e: Env, case_id: str, statuses: set[str], timeout: float = 60) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        v = httpx.get(f"{e.web}/api/cases/{case_id}", timeout=5).json()
        if v["status"] in statuses:
            return v
        assert time.monotonic() < deadline, v["status"]
        time.sleep(0.5)


def decide(e: Env, v: dict, decision: str) -> None:
    r = httpx.post(f"{e.web}/api/cases/{v['case_id']}/decision",
                   json={"proposal_id": v["state"]["proposal"]["proposal_id"], "decision": decision}, timeout=15)
    assert r.status_code == 200, r.text


def telecom_orders(e: Env, case_id: str) -> dict:
    return httpx.get(f"http://127.0.0.1:{e.telecom_port}/cases/{case_id}/orders", timeout=5).json()


def db_digest(e: Env) -> dict[str, str]:
    """A digest of every row in each database, independent of WAL side files."""
    out = {}
    for name in ("web.sqlite3", "telecom.sqlite3"):
        with sqlite3.connect(e.data_dir / name) as conn:
            out[name] = hashlib.sha256("\n".join(conn.iterdump()).encode()).hexdigest()
    return out


def test_a08_full_stop_at_approval_then_restart_and_approve(env):
    assert env.run("start.sh", "--rehearsal").returncode == 0
    case_id = open_case(env)
    before = wait_status(env, case_id, {"awaiting_approval"})
    pids = [env.pid(c) for c in ("telecom-api", "worker", "web")]

    stop = env.run("stop.sh")
    assert stop.returncode == 0 and not any(alive(p) for p in pids)
    assert env.run("_ctl.sh", "check-temporal").returncode == 0  # Temporal still reachable
    assert describe(case_id)["status"] == "RUNNING"

    assert env.run("start.sh", "--rehearsal").returncode == 0
    v = wait_status(env, case_id, {"awaiting_approval"}, timeout=10)
    assert v["run_id"] == before["run_id"] and v["state"]["proposal"] == before["state"]["proposal"]
    decide(env, v, "approve")
    done = wait_status(env, case_id, {"completed"})
    assert done["run_id"] == before["run_id"]
    assert [o["site"] for o in telecom_orders(env, case_id)["orders"]] == ["st-louis"]


def test_a08_test_run_leaves_presenter_case_intact(env):
    assert env.run("start.sh", "--rehearsal").returncode == 0
    case_id = open_case(env)
    before = wait_status(env, case_id, {"awaiting_approval"})
    pids = {c: env.pid(c) for c in ("telecom-api", "worker", "web")}
    attempts = httpx.get(f"{env.web}/api/cases/{case_id}/attempts", timeout=5).json()

    # The presenter's environment is in place; test.sh must override all of it.
    run = env.run("test.sh", "tests/e2e/test_a05_reject_and_blocked.py", "-k", "single_site", timeout=300)
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-3000:]
    assert "test.sh: passed" in run.stdout
    assert f"task queue {env.vars['TASK_QUEUE']}" not in run.stdout

    assert {c: env.pid(c) for c in pids} == pids and all(alive(p) for p in pids.values())
    after = wait_status(env, case_id, {"awaiting_approval"}, timeout=5)
    assert after["state"]["seq"] == before["state"]["seq"] and after["run_id"] == before["run_id"]
    assert httpx.get(f"{env.web}/api/cases/{case_id}/attempts", timeout=5).json() == attempts
    assert describe(case_id)["status"] == "RUNNING"
    decide(env, after, "approve")
    wait_status(env, case_id, {"completed"})
    assert len(telecom_orders(env, case_id)["orders"]) == 1


def test_a08_reset_is_scoped_refuses_and_keeps_history(tmp_path):
    a, b = Env(tmp_path / "a"), Env(tmp_path / "b")
    try:
        # Another demo directory with its own data, which reset must not touch.
        assert b.run("start.sh", "--rehearsal").returncode == 0
        other = open_case(b, "Upgrade our Tulsa branch to 1 Gbps.")
        wait_status(b, other, {"blocked"})
        assert b.run("stop.sh").returncode == 0
        b_before = db_digest(b)

        assert a.run("start.sh", "--rehearsal").returncode == 0
        done_id = open_case(a)
        decide(a, wait_status(a, done_id, {"awaiting_approval"}), "approve")
        wait_status(a, done_id, {"completed"})
        open_id = open_case(a)
        waiting = wait_status(a, open_id, {"awaiting_approval"})

        running = a.run("reset.sh", "--yes")
        assert running.returncode != 0 and "the app is running" in running.stderr and "Nothing was changed" in running.stderr

        assert a.run("stop.sh").returncode == 0
        a_before = db_digest(a)
        explain = a.run("reset.sh")
        assert explain.returncode == 0 and "changes nothing without --yes" in explain.stdout
        assert db_digest(a) == a_before

        refused = a.run("reset.sh", "--yes")
        assert refused.returncode != 0 and "open demo cases exist" in refused.stderr and open_id in refused.stderr

        unchecked = a.run("reset.sh", "--yes", TEMPORAL_ADDRESS=f"127.0.0.1:{free_port()}", TEMPORAL_CHECK_TIMEOUT="2")
        assert unchecked.returncode != 0 and "cannot check for open demo cases" in unchecked.stderr
        assert db_digest(a) == a_before

        # Finish the open case, then reset.
        assert a.run("start.sh", "--rehearsal").returncode == 0
        decide(a, waiting, "reject")
        wait_status(a, open_id, {"rejected"})
        assert a.run("stop.sh").returncode == 0

        keep = a.data_dir / "keep"
        keep.mkdir()
        for f in a.data_dir.glob("web.sqlite3*"):
            f.rename(keep / f.name)
        (a.data_dir / "web.sqlite3").write_bytes(b"not a database" * 100)
        corrupt = a.run("reset.sh", "--yes")
        assert corrupt.returncode != 0 and "cannot read the case list" in corrupt.stderr
        for f in a.data_dir.glob("web.sqlite3*"):
            f.unlink()
        for f in keep.iterdir():
            f.rename(a.data_dir / f.name)

        ok = a.run("reset.sh", "--yes")
        assert ok.returncode == 0, ok.stderr
        assert "Temporal history was not touched" in ok.stdout
        with sqlite3.connect(a.data_dir / "web.sqlite3") as conn:
            assert conn.execute("SELECT COUNT(*) FROM cases").fetchone()[0] == 0
        with sqlite3.connect(a.data_dir / "telecom.sqlite3") as conn:
            for table in ("orders", "order_attempts", "inventory_attempts", "inventory_counters"):
                assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, table
        assert (a.data_dir / "mode.json").exists() and (a.data_dir / "logs").exists()

        assert db_digest(b) == b_before  # scoped to its own data directory
        for case_id, status in ((done_id, "COMPLETED"), (open_id, "COMPLETED")):
            d = describe(case_id)
            assert d["status"] == status and d["events"] > 10  # history retained

        # The reseeded app serves fresh data.
        assert a.run("start.sh", "--rehearsal").returncode == 0
        assert httpx.get(f"{a.web}/api/cases", timeout=5).json()["cases"] == []
        assert telecom_orders(a, done_id)["orders"] == []
        fresh = open_case(a, "Can we take Tulsa only to 100 Mbps?")
        assert wait_status(a, fresh, {"awaiting_approval"})["state"]["decisions"][0]["current_mbps"] == 50
        decide(a, wait_status(a, fresh, {"awaiting_approval"}), "reject")
        wait_status(a, fresh, {"rejected"})
    finally:
        a.run("stop.sh")
        b.run("stop.sh")
