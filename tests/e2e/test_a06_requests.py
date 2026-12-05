"""A6: Tulsa only at 100 Mbps qualifies at the router limit; ambiguous or incomplete
requests cannot submit an order."""

from __future__ import annotations

from tests.e2e.helpers import assert_no_orders, decide, inventory, open_case, orders, wait_all, wait_for


def test_a06_tulsa_only_at_router_limit(stack):
    case = open_case(stack, "Can we take Tulsa only to 100 Mbps?")
    v = wait_for(stack, case["case_id"], {"awaiting_approval", "blocked", "error", "needs_clarification"}, timeout=60)
    assert v["status"] == "awaiting_approval", v
    assert v["state"]["check"]["sites"] == ["tulsa"] and v["state"]["check"]["requested_mbps"] == 100
    assert {a["site"] for a in inventory(stack, v["case_id"])} == {"tulsa"}  # only Tulsa is queried
    assert v["state"]["proposal"]["lines"] == [
        {"site": "tulsa", "site_name": "Tulsa", "service_id": "SVC-TUL-52803", "old_mbps": 50, "new_mbps": 100}
    ]
    assert orders(stack, v["case_id"])["orders"] == []
    assert decide(stack, v["case_id"], v["state"]["proposal"]["proposal_id"], "approve").status_code == 200
    done = wait_for(stack, v["case_id"], {"completed", "error"}, timeout=60)
    assert done["status"] == "completed"
    [order] = orders(stack, v["case_id"])["orders"]
    assert (order["site"], order["service_id"], order["old_mbps"], order["new_mbps"]) == ("tulsa", "SVC-TUL-52803", 50, 100)


def test_a06_incomplete_requests_cannot_order(stack):
    cases = {
        "missing speed": open_case(stack, "Please upgrade the Tulsa branch.")["case_id"],
        "missing site": open_case(stack, "Upgrade my customer to 1 Gbps.")["case_id"],
        "unknown site": open_case(stack, "Upgrade Springfield to 1 Gbps.")["case_id"],
    }
    views = wait_all(stack, list(cases.values()), {"needs_clarification", "blocked", "awaiting_approval", "error"}, timeout=60)
    for label, case_id in cases.items():
        v = views[case_id]
        assert v["status"] == "needs_clarification", (label, v)
        assert v["state"]["proposal"] is None and v["state"]["reason"]
        assert inventory(stack, case_id) == [], label  # nothing to look up until clarified
        assert_no_orders(stack, v)
    assert "Springfield" in views[cases["unknown site"]]["state"]["reason"]


def test_a06_missing_inventory_cannot_order(stack):
    case = open_case(stack, "Tulsa only at 100 Mbps", faults={"test_switches": {"missing_capacity": ["tulsa:router_capacity"]}})
    v = wait_for(stack, case["case_id"], {"blocked", "awaiting_approval", "error", "needs_clarification"}, timeout=60)
    assert v["status"] == "blocked", v
    [d] = v["state"]["decisions"]
    assert d["outcome"] != "eligible" and d["router_mbps"] is None
    assert "router_capacity" in " ".join(d["evidence_missing"]) or "router" in d["reason"]
    missing = [e for e in v["state"]["evidence"] if e["lookup"] == "router_capacity"]
    assert missing and missing[0]["status"] == "missing"
    assert_no_orders(stack, v)
