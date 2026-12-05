"""A3: the lost order response, alone in a fresh case, with the Worker up throughout."""

from __future__ import annotations

from tests.e2e.helpers import FEATURED, decide, open_case, order_sites, orders, wait_for


def approve_and_finish(stack, faults: dict) -> tuple[dict, dict]:
    case = open_and_wait(stack, faults)
    r = decide(stack, case["case_id"], case["state"]["proposal"]["proposal_id"], "approve")
    assert r.status_code == 200, r.text
    done = wait_for(stack, case["case_id"], {"completed", "error"}, timeout=90)
    return done, orders(stack, case["case_id"])


def open_and_wait(stack, faults: dict) -> dict:
    case = open_case(stack, FEATURED, faults=faults)
    v = wait_for(stack, case["case_id"], {"awaiting_approval", "error", "blocked"}, timeout=60)
    assert v["status"] == "awaiting_approval", v
    return v


def test_a03_lost_response_retries_with_same_key_and_receipt(stack):
    done, data = approve_and_finish(stack, {"lost_order_response": True})
    assert done["status"] == "completed", done
    attempts = data["attempts"]
    assert [(a["attempt_number"], a["http_status"], a["outcome"]) for a in attempts] == [
        (1, 503, "committed_response_lost"),
        (2, 200, "replayed"),
    ]
    assert attempts[0]["order_key"] == attempts[1]["order_key"]
    assert attempts[0]["receipt_id"] == attempts[1]["receipt_id"]
    assert attempts[0]["activity_id"] == attempts[1]["activity_id"]  # one Activity, two SDK attempts
    assert [a["activity_attempt"] for a in attempts] == [1, 2]
    assert order_sites(stack, done["case_id"]) == {"st-louis": 1, "tulsa": 0}
    receipt = data["orders"][0]
    assert receipt["receipt_id"] == attempts[0]["receipt_id"]
    assert done["state"]["orders"][0]["receipt_id"] == receipt["receipt_id"]
    assert done["order_count"] == 1


def test_a03_without_injection_one_submission(stack):
    done, data = approve_and_finish(stack, {})
    assert done["status"] == "completed", done
    assert [(a["attempt_number"], a["http_status"], a["outcome"]) for a in data["attempts"]] == [(1, 201, "created")]
    assert order_sites(stack, done["case_id"]) == {"st-louis": 1, "tulsa": 0}
    assert data["orders"][0]["service_id"] == "SVC-STL-40917"
    assert (data["orders"][0]["old_mbps"], data["orders"][0]["new_mbps"]) == (50, 1000)
