"""A11: equal speed, a lower speed and an unavailable current-speed record."""

from __future__ import annotations

from tests.e2e.helpers import assert_no_orders, open_case, wait_all


def test_a11_equal_lower_and_unknown(stack):
    cases = {
        "already_at_speed": open_case(stack, "Move St. Louis to 50 Mbps.")["case_id"],
        "downgrade": open_case(stack, "Set St. Louis to 20 Mbps.")["case_id"],
        "unknown": open_case(stack, "Upgrade St. Louis to 1 Gbps.",
                             faults={"test_switches": {"unavailable_current_speed": ["st-louis"]}})["case_id"],
    }
    views = wait_all(stack, list(cases.values()), {"blocked", "awaiting_approval", "error", "needs_clarification"}, timeout=60)
    labels = {"already_at_speed": "Already at requested speed", "downgrade": "Downgrade, outside the requested upgrade", "unknown": "Eligibility unknown"}
    for outcome, case_id in cases.items():
        v = views[case_id]
        assert v["status"] == "blocked", (outcome, v)
        [d] = v["state"]["decisions"]
        assert (d["site"], d["outcome"], d["outcome_label"]) == ("st-louis", outcome, labels[outcome])
        assert v["state"]["proposal"] is None and v["decision_status"] == "none"  # no approval prompt
        assert_no_orders(stack, v)
    assert views[cases["unknown"]]["state"]["decisions"][0]["current_mbps"] is None
    assert views[cases["downgrade"]]["state"]["decisions"][0]["requested_mbps"] == 20
