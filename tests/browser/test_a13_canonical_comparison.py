"""A13: compare the presenter screen with the pinned canonical-ai-demo frontend.

The reference page is served from a clone at the pinned commit with its backend
API stubbed out, and its own renderers draw an equivalent conversation (user
message, progress card, assistant reply, approval card, rail items, drawer). Both
pages are captured at a desktop and a narrow width. Computed styles of matching
elements are compared, and the narrow presenter screen is checked for horizontal
scrolling and reachable evidence, retry rows and approval controls.

Captures and the comparison table go to test-results/a13/ and
test-results/a13-comparison.json (gitignored). Set CANONICAL_DIR to use an
existing clone; otherwise .cache/canonical-ai-demo is used or cloned."""

from __future__ import annotations

import functools
import http.server
import json
import os
import re
import subprocess
import threading
from pathlib import Path

import pytest
from playwright.sync_api import expect

from shared.config import PROJECT_ROOT
from tests.support import free_port

PINNED = "5c81ec37c96767a885901d7a08bc3467b485fadb"
REPO = "https://github.com/temporal-sa/canonical-ai-demo"
DESKTOP = {"width": 1440, "height": 960}
NARROW = {"width": 390, "height": 844}
WAIT_MS = 90_000

# (reference selector, presenter selector, properties that must match)
MATCHED = [
    ("body", "body", ["background-color", "color", "font-family", "font-size"]),
    ("main", "main", ["padding-top", "padding-left", "padding-right"]),
    ("#chat", "#chat", ["max-width", "display", "row-gap"]),
    ("#composer", "#composer", ["max-width", "border-radius", "background-color", "border-top-color", "border-top-width",
                                "padding-left", "backdrop-filter", "box-shadow"]),
    ("#input", "#input", ["font-size", "color", "background-color"]),
    ("#send", "#send", ["background-color", "border-radius", "width", "height"]),
    ("#itinerary-rail", "#summary-rail", ["width", "background-color", "border-right-color", "border-right-width", "position", "left"]),
    ("#controls-toggle", "#controls-toggle", ["border-radius", "background-color", "border-top-color", "height", "font-size"]),
    ("#new-session-top", "#new-case-top", ["border-radius", "background-color", "border-top-color", "height", "font-size"]),
    ("#hero h1", "#hero h1", ["font-size", "font-weight", "letter-spacing", "color"]),
    (".msg.user", ".msg.user", ["background-color", "border-top-left-radius", "border-bottom-right-radius", "color", "font-size",
                                "align-self", "max-width", "padding-left"]),
    (".msg.assistant", ".msg.assistant", ["background-color", "border-top-right-radius", "color", "font-size", "align-self",
                                          "padding-left"]),
    (".progress-card", ".progress-card", ["background-color", "border-left-color", "border-left-width", "border-top-right-radius",
                                          "padding-left"]),
    (".approval-card", ".approval-card", ["background-color", "border-left-color", "border-left-width", "border-top-right-radius",
                                          "padding-left"]),
    (".approval-card .pill.approve", ".approval-card .pill.approve", ["border-radius", "font-size"]),
    ("#controls-panel", "#controls-panel", ["width", "background-color", "position", "right", "border-left-color"]),
]
STYLE_JS = """([sel, props]) => {
  const el = document.querySelector(sel);
  if (!el) return null;
  const cs = getComputedStyle(el);
  const r = el.getBoundingClientRect();
  const out = {rect: {x: Math.round(r.x), w: Math.round(r.width)}};
  for (const p of props) out[p] = cs.getPropertyValue(p).trim();
  return out;
}"""


@pytest.fixture(scope="module")
def canonical_web() -> Path:
    clone = Path(os.environ.get("CANONICAL_DIR") or PROJECT_ROOT / ".cache" / "canonical-ai-demo")
    if not (clone / ".git").exists():
        clone.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "--quiet", REPO, str(clone)], check=True, timeout=180)
    subprocess.run(["git", "-C", str(clone), "checkout", "--quiet", PINNED], check=True)
    head = subprocess.run(["git", "-C", str(clone), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    assert head == PINNED
    web = clone / "web"
    assert (web / "index.html").exists() and (web / "app.js").exists()
    return web


@pytest.fixture(scope="module")
def reference_url(canonical_web):
    port = free_port()
    handler = functools.partial(_QuietHandler, directory=str(canonical_web))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{port}/index.html"
    server.shutdown()


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):  # keep pytest output clean
        pass


def out_dir() -> Path:
    d = PROJECT_ROOT / "test-results" / "a13"
    d.mkdir(parents=True, exist_ok=True)
    return d


def shot(page, name: str) -> str:
    page.wait_for_timeout(700)  # let entry animations and smooth scrolls finish
    path = out_dir() / f"{name}.png"
    page.screenshot(path=str(path), full_page=False)
    return path.name


def styles(page, pairs_index: int) -> dict:
    page.evaluate("document.activeElement && document.activeElement.blur()")  # compare resting states, not :focus-within
    page.mouse.move(0, 0)
    page.wait_for_timeout(400)  # past the .18 s border and shadow transitions
    return {sel: page.evaluate(STYLE_JS, [sel, props]) for sel, props in
            [(p[pairs_index], p[2]) for p in MATCHED]}


def render_reference(page, url: str, shots: list[str], width_label: str) -> None:
    # Stub the canonical backend so the page renders without its gateway.
    page.route("http://localhost:8000/**", lambda route: route.fulfill(status=503, content_type="application/json", body="{}"))
    page.goto(url)
    expect(page.locator("#chat .msg.assistant")).to_have_count(1)  # the client greeting
    shots.append(shot(page, f"reference-{width_label}-opening"))
    page.evaluate("""() => {
      addMsg('user', 'Find me flights from New York to Athens on October 3rd.');
      renderProgress({phase: 'searching', searchesDone: 1, searchesTotal: 3,
        plan: [{query: 'Athens neighborhoods', reason: 'where to stay'}, {query: 'Acropolis hours'}, {query: 'Ferry to Santorini'}]});
      addMsg('assistant', 'I found **three flights**. The cheapest leaves at 6:05 pm.');
      renderItinerary([{itemId: 'a', kind: 'Flight', title: 'JFK to ATH', subtitle: 'Oct 3', price: 640},
                       {itemId: 'b', kind: 'Hotel', title: 'Plaka Suites', subtitle: '3 nights', price: 510}], 1150);
      showApprovalCard({action: 'checkout', amount: 1150, detail: 'Book 2 items for $1,150.00'});
    }""")
    shots.append(shot(page, f"reference-{width_label}-conversation"))
    page.evaluate("openControls()")
    expect(page.locator("#controls-panel")).to_have_class(re.compile(r"\bopen\b"))
    shots.append(shot(page, f"reference-{width_label}-drawer"))


def no_horizontal_scroll(page) -> int:
    return page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")


def overflowing(page, selector: str) -> list[str]:
    """Visible elements under selector whose right edge passes the viewport."""
    return page.evaluate("""(sel) => {
      const vw = document.documentElement.clientWidth;
      return [...document.querySelectorAll(sel)].filter((el) => {
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0 && r.right > vw + 1;
      }).map((el) => el.tagName.toLowerCase() + (el.className ? '.' + String(el.className).split(' ')[0] : ''));
    }""", selector)


def test_a13_canonical_comparison(stack, browser, reference_url):
    shots: list[str] = []
    record: dict = {"reference": {"repository": REPO, "commit": PINNED, "rendered": True,
                                  "how": "served statically from the pinned clone with its backend API stubbed; its own renderers drew the conversation"}}

    # Reference at desktop and narrow widths.
    ref = browser.new_context(viewport=DESKTOP)
    ref_page = ref.new_page()
    render_reference(ref_page, reference_url, shots, "desktop")
    ref_styles = styles(ref_page, 0)
    ref.close()
    ref_narrow = browser.new_context(viewport=NARROW)
    render_reference(ref_narrow.new_page(), reference_url, shots, "narrow")
    ref_narrow.close()

    # Presenter screen through the opening prompt, retry log, approval, receipt and drawer.
    ctx = browser.new_context(viewport=DESKTOP)
    page = ctx.new_page()
    page.goto(stack.web + "/")
    shots.append(shot(page, "presenter-desktop-opening"))
    page.set_viewport_size(NARROW)
    shots.append(shot(page, "presenter-narrow-opening"))
    narrow_findings: dict[str, object] = {"opening_overflow_px": no_horizontal_scroll(page)}
    page.set_viewport_size(DESKTOP)

    page.click("#send")
    page.wait_for_url(re.compile(r"/cases/[A-Za-z0-9_-]+$"))
    row = page.locator('.progress-card details[data-site="st-louis"][data-lookup="current_service_speed"]')
    expect(row.locator(".att")).to_contain_text("failed", timeout=WAIT_MS)
    row.locator("summary").click()
    shots.append(shot(page, "presenter-desktop-retry-log"))
    expect(page.locator("#status-chip")).to_have_text("Awaiting approval", timeout=WAIT_MS)
    expect(row.locator("li.attempt")).to_have_count(5)
    row.scroll_into_view_if_needed()
    shots.append(shot(page, "presenter-desktop-retry-log-complete"))
    page.locator(".approval-card").scroll_into_view_if_needed()
    shots.append(shot(page, "presenter-desktop-approval"))
    ours_styles = styles(page, 1)

    # Narrow width at the approval wait: evidence, retry rows and approval controls.
    page.set_viewport_size(NARROW)
    page.wait_for_timeout(400)
    expect(page.locator("#summary-rail")).to_be_hidden()
    narrow_findings["approval_overflow_px"] = no_horizontal_scroll(page)
    narrow_findings["approval_overflowing_elements"] = overflowing(page, "main *")
    table = page.locator(".msg.assistant table")
    table.scroll_into_view_if_needed()
    expect(table.locator('tr[data-site="tulsa"]')).to_contain_text("100 Mbps")
    # Each value sits on one line: no number or unit is broken across lines.
    narrow_findings["table_cells_wrapped"] = page.evaluate("""() => [...document.querySelectorAll('.msg.assistant td')]
      .filter((td) => { const lh = parseFloat(getComputedStyle(td).lineHeight) || 20; return td.getBoundingClientRect().height > lh * 1.9 + 8; })
      .map((td) => td.textContent)""")
    shots.append(shot(page, "presenter-narrow-evidence"))
    row.scroll_into_view_if_needed()
    expect(row.locator("li.attempt").nth(4)).to_be_visible()
    narrow_findings["tool_names_wrapped"] = page.evaluate("""() => [...document.querySelectorAll('.stage .tool')]
      .filter((el) => el.getBoundingClientRect().height > (parseFloat(getComputedStyle(el).lineHeight) || 16) * 1.5)
      .map((el) => el.textContent)""")
    shots.append(shot(page, "presenter-narrow-retry-log"))
    approve = page.locator(".approval-card button.approve")
    approve.scroll_into_view_if_needed()
    expect(approve).to_be_in_viewport()
    expect(page.locator(".approval-card button.reject")).to_be_in_viewport()
    shots.append(shot(page, "presenter-narrow-approval"))
    page.click("#controls-toggle")
    expect(page.locator("#controls-panel")).to_be_in_viewport()
    narrow_findings["drawer_overflow_px"] = no_horizontal_scroll(page)
    shots.append(shot(page, "presenter-narrow-drawer"))
    page.keyboard.press("Escape")

    # Approve from the narrow layout, then the receipt at both widths.
    approve.click()
    expect(page.locator("#status-chip")).to_have_text("Completed", timeout=WAIT_MS)
    page.locator(".receipt-card").scroll_into_view_if_needed()
    narrow_findings["receipt_overflow_px"] = no_horizontal_scroll(page)
    narrow_findings["receipt_overflowing_elements"] = overflowing(page, "main *")
    shots.append(shot(page, "presenter-narrow-receipt"))
    page.set_viewport_size(DESKTOP)
    page.locator(".receipt-card").scroll_into_view_if_needed()
    shots.append(shot(page, "presenter-desktop-receipt"))
    page.click("#controls-toggle")
    expect(page.locator("#controls-panel")).to_be_in_viewport()
    ours_styles["#controls-panel"] = page.evaluate(STYLE_JS, ["#controls-panel", MATCHED[-1][2]])
    shots.append(shot(page, "presenter-desktop-drawer"))
    ctx.close()

    # Compare.
    rows, mismatches = [], []
    for ref_sel, our_sel, props in MATCHED:
        r, o = ref_styles.get(ref_sel), ours_styles.get(our_sel)
        assert r is not None, f"reference has no {ref_sel}"
        assert o is not None, f"presenter screen has no {our_sel}"
        for p in props:
            same = r[p] == o[p]
            rows.append({"reference": ref_sel, "presenter": our_sel, "property": p, "reference_value": r[p],
                         "presenter_value": o[p], "match": same})
            if not same:
                mismatches.append(f"{our_sel} {p}: reference {r[p]!r}, presenter {o[p]!r}")

    # Layout checks at desktop width.
    chat_centre = ours_styles["#chat"]["rect"]["x"] + ours_styles["#chat"]["rect"]["w"] / 2
    ref_chat_centre = ref_styles["#chat"]["rect"]["x"] + ref_styles["#chat"]["rect"]["w"] / 2
    layout = {
        "chat_width_px": [ref_styles["#chat"]["rect"]["w"], ours_styles["#chat"]["rect"]["w"]],
        "chat_centre_x_px": [ref_chat_centre, chat_centre],
        "rail_x_px": [ref_styles["#itinerary-rail"]["rect"]["x"], ours_styles["#summary-rail"]["rect"]["x"]],
        "composer_width_px": [ref_styles["#composer"]["rect"]["w"], ours_styles["#composer"]["rect"]["w"]],
    }

    record.update({"viewports": {"desktop": DESKTOP, "narrow": NARROW}, "style_rows": rows, "mismatches": mismatches,
                   "desktop_layout": layout, "narrow_presenter": narrow_findings, "screenshots": shots})
    (PROJECT_ROOT / "test-results" / "a13-comparison.json").write_text(json.dumps(record, indent=2) + "\n")

    assert not mismatches, "\n".join(mismatches)
    assert abs(chat_centre - ref_chat_centre) <= 2 and layout["chat_width_px"][0] == layout["chat_width_px"][1]
    assert layout["rail_x_px"][0] == layout["rail_x_px"][1] and layout["composer_width_px"][0] == layout["composer_width_px"][1]
    for key in ("opening_overflow_px", "approval_overflow_px", "drawer_overflow_px", "receipt_overflow_px"):
        assert narrow_findings[key] <= 0, (key, narrow_findings)
    assert not narrow_findings["approval_overflowing_elements"], narrow_findings
    assert not narrow_findings["receipt_overflowing_elements"], narrow_findings
    assert not narrow_findings["table_cells_wrapped"], narrow_findings
    assert not narrow_findings["tool_names_wrapped"], narrow_findings
