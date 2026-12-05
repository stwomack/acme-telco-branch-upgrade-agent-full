"""A12: both lookup faults with the Worker running, against an independent fault-off case."""

from __future__ import annotations

from tests.e2e.helpers import (
    FEATURED, LOOKUPS, MODEL, assert_no_orders, by_lookup, decide, history, inventory, open_case, wait_for,
)

FAULTED = [("st-louis", "current_service_speed"), ("tulsa", "router_capacity")]


def test_a12_both_faults_and_fault_off_case(stack):
    faulted_id = open_case(stack, FEATURED, faults={"st_louis_current_speed": True, "tulsa_router_capacity": True})["case_id"]
    clean_id = open_case(stack, FEATURED)["case_id"]
    stop = {"awaiting_approval", "blocked", "error", "needs_clarification"}
    clean = wait_for(stack, clean_id, stop, timeout=60)
    faulted = wait_for(stack, faulted_id, stop, timeout=150)
    assert faulted["status"] == clean["status"] == "awaiting_approval"

    rows = by_lookup(inventory(stack, faulted_id))
    lookups = [h for h in history(faulted_id) if h["type"] in LOOKUPS]
    assert len(lookups) == 6  # one Activity per lookup: retries are attempts, not new tool calls
    for key in FAULTED:
        attempts = rows[key]
        assert [a["http_status"] for a in attempts] == [503, 503, 503, 503, 200], key
        assert [a["activity_attempt"] for a in attempts] == [1, 2, 3, 4, 5], key
        assert [a["request_number"] for a in attempts] == [1, 2, 3, 4, 5], key
        assert len({a["activity_id"] for a in attempts}) == 1, key
        [scheduled] = [h for h in lookups if h["activity_id"] == attempts[0]["activity_id"]]
        assert scheduled["attempt"] == 5 and scheduled["completed"]
    for key, attempts in rows.items():
        if key not in FAULTED:
            assert [a["http_status"] for a in attempts] == [200], key

    # Correct evidence and the same proposal as the fault-off case.
    values = {(e["site"], e["lookup"]): e["value"] for e in faulted["state"]["evidence"]}
    assert values == {
        ("st-louis", "current_service_speed"): 50, ("st-louis", "circuit_capacity"): 1000, ("st-louis", "router_capacity"): 2000,
        ("tulsa", "current_service_speed"): 50, ("tulsa", "circuit_capacity"): 1000, ("tulsa", "router_capacity"): 100,
    }
    assert faulted["state"]["proposal"]["lines"] == clean["state"]["proposal"]["lines"]

    # No extra model decision to retry.
    model_faulted = [h for h in history(faulted_id) if h["type"] == MODEL]
    model_clean = [h for h in history(clean_id) if h["type"] == MODEL]
    assert len(model_faulted) == len(model_clean) == faulted["state"]["model_calls"] == clean["state"]["model_calls"]
    assert all(h["attempt"] == 1 for h in model_faulted)

    # Fault-off case: first request succeeds for every lookup; counters are per case and tool.
    clean_rows = by_lookup(inventory(stack, clean_id))
    assert len(clean_rows) == 6
    for key, attempts in clean_rows.items():
        assert [(a["http_status"], a["request_number"], a["activity_attempt"]) for a in attempts] == [(200, 1, 1)], key
        assert all(a["case_id"] == clean_id for a in attempts)
    assert all(a["case_id"] == faulted_id for a in inventory(stack, faulted_id))

    # Close both cases without orders.
    for v in (faulted, clean):
        assert decide(stack, v["case_id"], v["state"]["proposal"]["proposal_id"], "reject").status_code == 200
        assert_no_orders(stack, wait_for(stack, v["case_id"], {"rejected"}, timeout=30))
