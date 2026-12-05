import pytest

from shared.fixtures import SITES
from worker.decision import (
    ALREADY_AT_SPEED,
    BLOCKED,
    DOWNGRADE,
    ELIGIBLE,
    UNKNOWN,
    SiteEvidence,
    check_request,
    decide_site,
    evaluate,
    format_speed,
    format_speed_short,
    normalize_site,
    order_request,
    parse_speed,
)


def results_for(site, *, current=True, circuit=True, router=True):
    """Tool results built from the fixtures. Pass a value to override, None for missing."""
    fx = SITES[site]
    rows = []
    for lookup, flag, fixture in [
        ("current_service_speed", current, fx.subscribed_mbps),
        ("circuit_capacity", circuit, fx.circuit_limit_mbps),
        ("router_capacity", router, fx.router_limit_mbps),
    ]:
        if flag is None:
            rows.append({"site": site, "lookup": lookup, "status": "missing", "value": None})
            continue
        value = fixture if flag is True else flag
        row = {"site": site, "lookup": lookup, "status": "ok", "value": value}
        if lookup == "current_service_speed":
            row["service_id"] = fx.service_id
        rows.append(row)
    return rows


CASES = [
    # name, sites, speed text, overrides per site, expected {site: (outcome, limiting component)}, order count
    ("featured", ["st-louis", "tulsa"], "1 Gbps", {}, {"st-louis": (ELIGIBLE, None), "tulsa": (BLOCKED, "router")}, 1),
    ("tulsa at 1 Gbps", ["tulsa"], "1 Gbps", {}, {"tulsa": (BLOCKED, "router")}, 0),
    ("st louis at 2 Gbps", ["st-louis"], "2 Gbps", {}, {"st-louis": (BLOCKED, "circuit")}, 0),
    ("tulsa at 100 Mbps", ["tulsa"], "100 Mbps", {}, {"tulsa": (ELIGIBLE, None)}, 1),
    ("st louis at 50 Mbps", ["st-louis"], "50 Mbps", {}, {"st-louis": (ALREADY_AT_SPEED, None)}, 0),
    ("st louis below 50 Mbps", ["st-louis"], "20 Mbps", {}, {"st-louis": (DOWNGRADE, None)}, 0),
    ("missing current speed", ["st-louis"], "1 Gbps", {"st-louis": {"current": None}}, {"st-louis": (UNKNOWN, None)}, 0),
    ("missing router capacity", ["st-louis"], "1 Gbps", {"st-louis": {"router": None}}, {"st-louis": (BLOCKED, None)}, 0),
    ("missing circuit, known short router", ["tulsa"], "1 Gbps", {"tulsa": {"circuit": None}}, {"tulsa": (BLOCKED, "router")}, 0),
]


@pytest.mark.parametrize("name,sites,speed,overrides,expected,orders", CASES, ids=[c[0] for c in CASES])
def test_outcomes(name, sites, speed, overrides, expected, orders):
    check = check_request(sites, speed)
    assert check.ok
    results = [r for s in sites for r in results_for(s, **overrides.get(s, {}))]
    out = evaluate("case-1", check.sites, check.requested_mbps, results)
    got = {d["site"]: (d["outcome"], d["limiting_component"]) for d in out["decisions"]}
    assert got == expected
    assert out["order_count"] == orders
    assert out["requires_approval"] is (orders > 0)
    assert len(out["reasons"]) == len(sites)
    if orders == 0:
        assert out["proposal"] is None


def test_featured_proposal_contents():
    results = results_for("st-louis") + results_for("tulsa")
    out = evaluate("case-9", ["st-louis", "tulsa"], 1000, results)
    p = out["proposal"]
    assert p["lines"] == [
        {"site": "st-louis", "site_name": "St. Louis", "service_id": "SVC-STL-40917", "old_mbps": 50, "new_mbps": 1000}
    ]
    assert p["proposal_id"].startswith("prop-")
    tulsa = next(d for d in out["decisions"] if d["site"] == "tulsa")
    assert tulsa["limiting_mbps"] == 100
    assert "100 Mbps" in tulsa["reason"] and "router" in tulsa["reason"]
    stl = next(d for d in out["decisions"] if d["site"] == "st-louis")
    assert "50 Mbps to 1,000 Mbps" in stl["reason"]


def test_proposal_id_is_deterministic_and_bound_to_contents():
    r = results_for("st-louis")
    a = evaluate("case-1", ["st-louis"], 1000, r)["proposal"]["proposal_id"]
    b = evaluate("case-1", ["st-louis"], 1000, r)["proposal"]["proposal_id"]
    c = evaluate("case-2", ["st-louis"], 1000, r)["proposal"]["proposal_id"]
    d = evaluate("case-1", ["st-louis"], 2000, results_for("st-louis", circuit=2000))["proposal"]["proposal_id"]
    assert a == b and a != c and a != d


def test_order_contents_come_only_from_evidence():
    results = results_for("st-louis", current=75)  # evidence differs from fixture
    out = evaluate("case-1", ["st-louis"], 1000, results)
    line = out["proposal"]["lines"][0]
    assert line["old_mbps"] == 75
    body = order_request("case-1", out["proposal"], line)
    assert body == {
        "case_id": "case-1",
        "site": "st-louis",
        "proposal_id": out["proposal"]["proposal_id"],
        "service_id": "SVC-STL-40917",
        "old_mbps": 75,
        "new_mbps": 1000,
    }


def test_successful_result_wins_over_earlier_failure():
    results = [{"site": "st-louis", "lookup": "current_service_speed", "status": "failed", "value": None}] + results_for("st-louis")
    out = evaluate("case-1", ["st-louis"], 1000, results)
    assert out["decisions"][0]["outcome"] == ELIGIBLE


def test_failed_value_is_ignored_even_if_present():
    results = results_for("st-louis", current=None)
    results[0] = {"site": "st-louis", "lookup": "current_service_speed", "status": "failed", "value": 50}
    assert evaluate("case-1", ["st-louis"], 1000, results)["decisions"][0]["outcome"] == UNKNOWN


def test_results_for_unrequested_sites_are_ignored():
    results = results_for("st-louis") + results_for("tulsa")
    out = evaluate("case-1", ["tulsa"], 100, results)
    assert [d["site"] for d in out["decisions"]] == ["tulsa"]


def test_missing_service_id_is_not_eligible():
    ev = SiteEvidence(site="st-louis", current_mbps=50, circuit_mbps=1000, router_mbps=2000, service_id=None)
    assert decide_site(ev, 1000).outcome == UNKNOWN


def test_capacity_exactly_at_target_is_eligible():
    ev = SiteEvidence(site="tulsa", current_mbps=50, circuit_mbps=1000, router_mbps=100, service_id="SVC-TUL-52803")
    assert decide_site(ev, 100).outcome == ELIGIBLE
    assert decide_site(ev, 101).outcome == BLOCKED


@pytest.mark.parametrize(
    "text,mbps",
    [
        ("1 Gbps", 1000), ("1Gbps", 1000), ("1 gig", 1000), ("2 Gbps", 2000), ("1.5 Gbps", 1500),
        ("100 Mbps", 100), ("1,000 Mbps", 1000), ("1000", 1000), ("50 mbps", 50), (1000, 1000),
        ("fast", None), ("", None), (None, None), ("0 Mbps", None), (True, None),
    ],
)
def test_parse_speed(text, mbps):
    assert parse_speed(text) == mbps


def test_format_speed():
    assert format_speed(1000) == "1,000 Mbps"
    assert format_speed(50) == "50 Mbps"
    assert format_speed(None) == "unknown"
    assert format_speed_short(1000) == "1 Gbps"
    assert format_speed_short(2500) == "2.5 Gbps"
    assert format_speed_short(100) == "100 Mbps"
    assert parse_speed("1 Gbps") == parse_speed("1,000 Mbps")


@pytest.mark.parametrize(
    "text,site",
    [("St. Louis", "st-louis"), ("saint louis", "st-louis"), ("St Louis branch", "st-louis"), ("Tulsa", "tulsa"),
     ("TULSA site", "tulsa"), ("Springfield", None), ("", None)],
)
def test_normalize_site(text, site):
    assert normalize_site(text) == site


def test_request_needs_clarification():
    assert not check_request([], "1 Gbps").ok
    assert not check_request(["Tulsa"], None).ok
    assert not check_request(["Tulsa"], "fast").ok
    bad = check_request(["Tulsa", "Springfield"], "1 Gbps")
    assert not bad.ok and bad.unsupported_sites == ["Springfield"] and "Springfield" in bad.clarification
    good = check_request(["St. Louis", "tulsa", "Tulsa"], "1 Gbps")
    assert good.ok and good.sites == ["st-louis", "tulsa"] and good.requested_mbps == 1000
