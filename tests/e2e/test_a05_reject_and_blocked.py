"""A5: a rejected proposal and two all-blocked single-site requests."""

from __future__ import annotations

from tests.e2e.helpers import FEATURED, assert_no_orders, decide, open_case, wait_all, wait_for


def test_a05_reject_creates_zero_orders(stack):
    case = open_case(stack, FEATURED)
    v = wait_for(stack, case["case_id"], {"awaiting_approval"}, timeout=60)
    r = decide(stack, v["case_id"], v["state"]["proposal"]["proposal_id"], "reject")
    assert r.status_code == 200, r.text
    done = wait_for(stack, v["case_id"], {"rejected", "completed", "error"}, timeout=60)
    assert done["status"] == "rejected"
    assert done["state"]["decision"]["decision"] == "reject" and done["state"]["decision"]["applied"] is True
    assert_no_orders(stack, done)


def test_a05_single_site_requests_blocked_without_approval(stack):
    cases = {
        "tulsa": open_case(stack, "Upgrade our Tulsa branch to 1 Gbps.")["case_id"],
        "st-louis": open_case(stack, "Upgrade the St. Louis branch to 2 Gbps.")["case_id"],
    }
    views = wait_all(stack, list(cases.values()), {"blocked", "awaiting_approval", "error", "needs_clarification"}, timeout=60)
    expected = {"tulsa": ("router", 100, 1000), "st-louis": ("circuit", 1000, 2000)}
    for site, case_id in cases.items():
        v = views[case_id]
        assert v["status"] == "blocked", v
        assert v["state"]["proposal"] is None
        assert v["decision_status"] == "none"
        [d] = v["state"]["decisions"]
        component, limit, requested = expected[site]
        assert (d["site"], d["outcome"], d["limiting_component"], d["limiting_mbps"], d["requested_mbps"]) == (site, "blocked", component, limit, requested)
        assert f"{limit:,} Mbps" in d["reason"]
        assert_no_orders(stack, v)
        # No approval prompt: a decision cannot even be sent.
        assert decide(stack, case_id, "prop-000000000000", "approve").status_code == 409
