"""A7: a transient model failure recovers within its budget; a permanently unavailable
lookup, a permanently failing model and invalid or repeated tool choices stop with a
visible reason and zero orders."""

from __future__ import annotations

from playwright.sync_api import expect

from tests.e2e.helpers import MODEL, assert_no_orders, by_lookup, decide, history, inventory, open_case, wait_for

TULSA = "Tulsa only at 100 Mbps"
MODEL_MAX_ATTEMPTS = 4


def test_a07_failures(stack, page):
    ids = {
        "transient": open_case(stack, TULSA, test_behaviors={"transient_model_failures": 2})["case_id"],
        "lookup_down": open_case(stack, TULSA, faults={"test_switches": {"always_unavailable": ["tulsa:router_capacity"]}})["case_id"],
        "model_down": open_case(stack, TULSA, test_behaviors={"model_always_fails": True})["case_id"],
        "bad_tools": open_case(stack, TULSA, test_behaviors={"repeat_tool": 3, "invalid_tool_name": True, "invalid_arguments": True})["case_id"],
    }
    stop = {"awaiting_approval", "blocked", "error", "completed", "needs_clarification"}

    # Transient model failure: the same model Activity succeeds on attempt 3 of 4.
    v = wait_for(stack, ids["transient"], stop, timeout=60)
    assert v["status"] == "awaiting_approval", v
    model = [h for h in history(ids["transient"]) if h["type"] == MODEL]
    assert model[0]["attempt"] == 3 <= MODEL_MAX_ATTEMPTS and all(h["attempt"] == 1 for h in model[1:])
    assert decide(stack, ids["transient"], v["state"]["proposal"]["proposal_id"], "reject").status_code == 200
    assert_no_orders(stack, wait_for(stack, ids["transient"], {"rejected"}, timeout=30))

    # Permanently failing model: the case stops with the provider error and no orders.
    v = wait_for(stack, ids["model_down"], stop, timeout=60)
    assert v["status"] == "error" and "model_always_fails" in v["state"]["reason"], v
    assert len([h for h in history(ids["model_down"]) if h["type"] == MODEL]) == 1
    assert_no_orders(stack, v)

    # Invalid names, invalid arguments and repeats exhaust the tool budget.
    v = wait_for(stack, ids["bad_tools"], stop, timeout=60)
    assert v["status"] == "error" and "budget" in v["state"]["reason"], v
    assert {r["reason"] for r in v["state"]["rejected_tool_calls"]} == {"unknown tool", "invalid arguments"}
    assert len(inventory(stack, ids["bad_tools"])) == 3  # repeats answered from the record
    assert_no_orders(stack, v)

    # The reason is visible to the representative.
    page.goto(f"{stack.web}/cases/{ids['bad_tools']}")
    expect(page.locator("#status-chip")).to_have_text("Error")
    expect(page.locator(".msg.assistant.error")).to_contain_text("budget")
    expect(page.locator(".msg.assistant.error")).to_contain_text("No orders were submitted.")

    # Permanently unavailable lookup: six real 503s inside one Activity, then a hold.
    v = wait_for(stack, ids["lookup_down"], stop, timeout=120)
    assert v["status"] == "blocked", v
    assert "router capacity could not be verified" in v["state"]["reason"]
    rows = by_lookup(inventory(stack, ids["lookup_down"]))[("tulsa", "router_capacity")]
    assert [a["http_status"] for a in rows] == [503] * 6
    assert [a["activity_attempt"] for a in rows] == [1, 2, 3, 4, 5, 6] and len({a["activity_id"] for a in rows}) == 1
    assert v["state"]["proposal"] is None
    assert_no_orders(stack, v)
    page.goto(f"{stack.web}/cases/{ids['lookup_down']}")
    expect(page.locator("#status-chip")).to_have_text("Blocked, no eligible sites")
    expect(page.locator('.msg.assistant table tr[data-site="tulsa"]')).to_be_visible()
