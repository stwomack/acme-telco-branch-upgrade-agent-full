"""A1 in a real browser: the featured request in rehearsal mode, from a fresh stack.

Both site cards show 50 Mbps subscribed, the requested speed and the exact circuit
and router limits. The St. Louis proposal shows 50 to 1,000 Mbps on its existing
service, only St. Louis is eligible, and no order exists before approval, checked
on screen and in the telecom API's own store."""

from __future__ import annotations

import re

import httpx
from playwright.sync_api import expect

WAIT_MS = 90_000


def persisted_orders(stack, case_id: str) -> list[dict]:
    r = httpx.get(f"{stack.telecom}/cases/{case_id}/orders", timeout=5)
    r.raise_for_status()
    return r.json()["orders"]


def test_a01_main_path(stack, page):
    FEATURED = httpx.get(f"{stack.web}/api/config", timeout=5).json()["featured_request"]
    assert "St. Louis and Tulsa" in FEATURED and "1 Gbps" in FEATURED
    page.goto(stack.web + "/")
    expect(page).to_have_title(re.compile("Branch upgrade agent"))
    expect(page.locator("h1")).to_have_text("Branch upgrade agent")
    expect(page.locator("#hero")).to_contain_text("Acme Telco Business service representative")
    expect(page.locator("#mode-chip")).to_have_text("Scripted rehearsal")
    expect(page.locator("#input")).to_have_value(FEATURED)

    # Featured defaults in the drawer: St. Louis fault on, lost order response off.
    page.click("#controls-toggle")
    expect(page.locator("#fault-stl")).to_be_checked()
    expect(page.locator("#fault-tulsa")).not_to_be_checked()
    expect(page.locator("#fault-lost")).not_to_be_checked()
    expect(page.locator("#worker-state")).to_have_text("Online")
    page.keyboard.press("Escape")

    page.click("#send")
    page.wait_for_url(re.compile(r"/cases/[A-Za-z0-9_-]+$"))
    case_id = page.url.rsplit("/", 1)[1]
    expect(page.locator(".msg.user")).to_have_text(FEATURED)
    expect(page.locator("#case-link")).to_have_attribute("href", re.compile(f"/workflows/{case_id}"))

    approval = page.locator(".approval-card")
    expect(approval).to_be_visible(timeout=WAIT_MS)
    expect(page.locator("#status-chip")).to_have_text("Awaiting approval")

    # Branch summary: exact facts for both customer sites.
    stl = page.locator('.site-card[data-site="st-louis"]')
    tul = page.locator('.site-card[data-site="tulsa"]')
    expect(stl.locator("dd.cur")).to_have_text("50 Mbps")
    expect(stl.locator("dd.req")).to_have_text("1,000 Mbps")
    expect(stl.locator("dd.circuit")).to_have_text("1,000 Mbps")
    expect(stl.locator("dd.router")).to_have_text("2,000 Mbps")
    expect(stl.locator(".outcome")).to_have_class(re.compile(r"\beligible\b"))
    expect(tul.locator("dd.cur")).to_have_text("50 Mbps")
    expect(tul.locator("dd.req")).to_have_text("1,000 Mbps")
    expect(tul.locator("dd.circuit")).to_have_text("1,000 Mbps")
    expect(tul.locator("dd.router")).to_have_text("100 Mbps")
    expect(tul.locator("dd.router")).to_have_class(re.compile(r"\blimit\b"))
    expect(tul.locator(".outcome")).to_have_class(re.compile(r"\bblocked\b"))

    # The proposal: St. Louis only, on its existing service, 50 to 1,000 Mbps.
    lines = approval.locator(".conf-args .line")
    expect(lines).to_have_count(1)
    expect(lines.first).to_have_attribute("data-site", "st-louis")
    expect(lines.first).to_contain_text("SVC-STL-40917")
    expect(lines.first).to_contain_text("50 Mbps to 1,000 Mbps")
    expect(approval).to_contain_text("Eligible sites: St. Louis.")
    expect(approval).not_to_contain_text("SVC-TUL")
    expect(page.locator("#orders-before")).to_have_text("0")
    expect(page.locator("#summary-orders")).to_have_text("0")
    assert persisted_orders(stack, case_id) == []

    # The five St. Louis HTTP results expand from the progress card.
    row = page.locator('.progress-card details[data-site="st-louis"][data-lookup="current_service_speed"]')
    expect(row.locator(".att")).to_have_text("5 attempts, 4 failed")
    row.locator("summary").click()
    attempts = row.locator("li.attempt")
    expect(attempts).to_have_count(5)
    expect(attempts.nth(0)).to_contain_text("HTTP 503")
    expect(attempts.nth(4)).to_contain_text("HTTP 200")
    expect(attempts.first).to_be_visible()
    page.wait_for_timeout(1500)  # across at least one poll re-render
    expect(attempts.first).to_be_visible()

    # State, including the expanded row, survives a refresh.
    page.reload()
    expect(page.locator(".approval-card .conf-args .line")).to_have_count(1)
    expect(page.locator('.progress-card details[data-site="st-louis"][data-lookup="current_service_speed"] li.attempt').first).to_be_visible()

    # The crash command is offered while the case waits for approval.
    page.click("#controls-toggle")
    expect(page.locator("#crash-row")).to_be_visible()
    expect(page.locator("#crash-cmd")).to_contain_text("worker-crash")
    page.keyboard.press("Escape")

    # At 900 px and below the rail hides and the facts stay in the conversation.
    page.set_viewport_size({"width": 820, "height": 900})
    expect(page.locator("#summary-rail")).to_be_hidden()
    findings = page.locator('.msg.assistant table tr[data-site="tulsa"]')
    expect(findings).to_contain_text("100 Mbps")
    expect(page.locator('.msg.assistant table tr[data-site="st-louis"]')).to_contain_text("2,000 Mbps")
    page.set_viewport_size({"width": 1440, "height": 960})

    # Approve: one order, persisted by the telecom API, with a receipt on screen.
    page.locator(".approval-card button.approve").click()
    expect(page.locator("#status-chip")).to_have_text("Completed", timeout=WAIT_MS)
    receipt = page.locator(".receipt-card")
    expect(receipt).to_be_visible()
    orders = persisted_orders(stack, case_id)
    assert len(orders) == 1
    order = orders[0]
    assert (order["site"], order["service_id"], order["old_mbps"], order["new_mbps"]) == ("st-louis", "SVC-STL-40917", 50, 1000)
    expect(receipt).to_contain_text(order["receipt_id"])
    expect(page.locator("#summary-orders")).to_have_text("1")
