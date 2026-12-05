"""Decision engine: per-site outcomes and proposals from recorded evidence.

Pure functions with no I/O, clock or randomness, so the Workflow can call them
directly. Eligibility and order contents come only from structured tool
results, never from model prose.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field

from shared.constants import LOOKUP_CIRCUIT_CAPACITY, LOOKUP_CURRENT_SERVICE_SPEED, LOOKUP_ROUTER_CAPACITY
from shared.fixtures import SITES

# Outcomes
UNKNOWN = "unknown"
ALREADY_AT_SPEED = "already_at_speed"
DOWNGRADE = "downgrade"
BLOCKED = "blocked"
ELIGIBLE = "eligible"

OUTCOME_LABELS = {
    UNKNOWN: "Eligibility unknown",
    ALREADY_AT_SPEED: "Already at requested speed",
    DOWNGRADE: "Downgrade, outside the requested upgrade",
    BLOCKED: "Hold",
    ELIGIBLE: "Eligible for upgrade",
}

COMPONENT_CIRCUIT = "circuit"
COMPONENT_ROUTER = "router"
COMPONENT_LABELS = {COMPONENT_CIRCUIT: "circuit", COMPONENT_ROUTER: "router"}

# Tool result statuses recorded by the Workflow
RESULT_OK = "ok"
RESULT_MISSING = "missing"  # the record or value is not available (permanent)
RESULT_FAILED = "failed"  # the lookup exhausted its retries or failed permanently

# ---------------------------------------------------------------------------
# Units


_SPEED_RE = re.compile(r"^\s*(\d+(?:[.,]\d+)*)\s*(g|gb|gbps|gbit/s|gig|m|mb|mbps|mbit/s|meg)?\s*$", re.IGNORECASE)


def parse_speed(text: str | int | float | None) -> int | None:
    """Parse '1 Gbps', '1,000 Mbps', '100' or 1000 into whole Mbps. None when unparseable."""
    if text is None or isinstance(text, bool):
        return None
    if isinstance(text, (int, float)):
        return int(round(text)) if text > 0 else None
    m = _SPEED_RE.match(text)
    if not m:
        return None
    number, unit = m.group(1), (m.group(2) or "mbps").lower()
    if "," in number and "." not in number and re.fullmatch(r"\d{1,3}(,\d{3})+", number):
        number = number.replace(",", "")
    number = number.replace(",", ".")
    try:
        value = float(number)
    except ValueError:
        return None
    mbps = value * 1000 if unit.startswith("g") else value
    result = int(round(mbps))
    return result if result > 0 else None


def format_speed(mbps: int | None) -> str:
    """1000 -> '1,000 Mbps'. None -> 'unknown'."""
    if mbps is None:
        return "unknown"
    return f"{mbps:,} Mbps"


def format_speed_short(mbps: int | None) -> str:
    """1000 -> '1 Gbps', 2500 -> '2.5 Gbps', 100 -> '100 Mbps'."""
    if mbps is None:
        return "unknown"
    if mbps >= 1000 and mbps % 100 == 0:
        gbps = mbps / 1000
        return f"{gbps:g} Gbps"
    return format_speed(mbps)


# ---------------------------------------------------------------------------
# Request validation

_SITE_ALIASES = {
    "st-louis": ("st. louis", "st louis", "saint louis", "st.louis", "stl", "st-louis"),
    "tulsa": ("tulsa", "tul"),
}


def normalize_site(text: str | None) -> str | None:
    if not text:
        return None
    key = re.sub(r"\s+", " ", text.strip().lower())
    key = key.removesuffix(" branch").removesuffix(" site").strip()
    for site_id, aliases in _SITE_ALIASES.items():
        if key in aliases:
            return site_id
    return None


@dataclass(frozen=True)
class RequestCheck:
    ok: bool
    sites: list[str]
    requested_mbps: int | None
    clarification: str | None = None
    unsupported_sites: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def check_request(sites: list[str] | None, speed: str | int | None) -> RequestCheck:
    """Validate interpreted sites and speed. Anything incomplete needs clarification."""
    raw_sites = [s for s in (sites or []) if s and str(s).strip()]
    resolved: list[str] = []
    unsupported: list[str] = []
    for raw in raw_sites:
        site_id = normalize_site(str(raw))
        if site_id is None:
            unsupported.append(str(raw))
        elif site_id not in resolved:
            resolved.append(site_id)
    mbps = parse_speed(speed)
    problems = []
    if unsupported:
        problems.append("These sites are not on this customer's account: " + ", ".join(unsupported) + ".")
    if not raw_sites:
        problems.append("Which branches should I check? This customer has St. Louis and Tulsa.")
    if mbps is None:
        problems.append("What speed does the customer want, for example 1 Gbps or 100 Mbps?")
    if problems:
        return RequestCheck(False, resolved, mbps, " ".join(problems), unsupported)
    return RequestCheck(True, resolved, mbps)


# ---------------------------------------------------------------------------
# Evidence


@dataclass
class SiteEvidence:
    site: str
    current_mbps: int | None = None
    service_id: str | None = None
    circuit_mbps: int | None = None
    router_mbps: int | None = None
    notes: dict[str, str] = field(default_factory=dict)  # lookup -> why the value is absent


def evidence_from_results(sites: list[str], results: list[dict]) -> dict[str, SiteEvidence]:
    """Build per-site evidence from recorded tool results.

    Each result is {"site", "lookup", "status", "value", "service_id"?, "detail"?}.
    A successful result for a lookup always wins over a failed or missing one.
    """
    evidence = {s: SiteEvidence(site=s) for s in sites}
    for r in results:
        ev = evidence.get(r.get("site"))
        if ev is None:
            continue
        lookup, status = r.get("lookup"), r.get("status")
        value = r.get("value") if status == RESULT_OK else None
        if isinstance(value, bool) or (value is not None and not isinstance(value, int)):
            value = None
        attr = {
            LOOKUP_CURRENT_SERVICE_SPEED: "current_mbps",
            LOOKUP_CIRCUIT_CAPACITY: "circuit_mbps",
            LOOKUP_ROUTER_CAPACITY: "router_mbps",
        }.get(lookup)
        if attr is None:
            continue
        if value is not None:
            setattr(ev, attr, value)
            ev.notes.pop(lookup, None)
            if lookup == LOOKUP_CURRENT_SERVICE_SPEED and r.get("service_id"):
                ev.service_id = r["service_id"]
        elif getattr(ev, attr) is None:
            ev.notes[lookup] = r.get("detail") or ("not available" if status == RESULT_MISSING else "lookup failed")
    return evidence


# ---------------------------------------------------------------------------
# Decisions


@dataclass(frozen=True)
class SiteDecision:
    site: str
    site_name: str
    outcome: str
    outcome_label: str
    reason: str
    requested_mbps: int
    current_mbps: int | None
    circuit_mbps: int | None
    router_mbps: int | None
    service_id: str | None
    limiting_component: str | None = None
    limiting_mbps: int | None = None
    evidence_missing: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def _site_name(site: str) -> str:
    s = SITES.get(site)
    return s.name if s else site


def decide_site(ev: SiteEvidence, requested_mbps: int) -> SiteDecision:
    name = _site_name(ev.site)
    base = dict(
        site=ev.site,
        site_name=name,
        requested_mbps=requested_mbps,
        current_mbps=ev.current_mbps,
        circuit_mbps=ev.circuit_mbps,
        router_mbps=ev.router_mbps,
        service_id=ev.service_id,
    )
    want = format_speed(requested_mbps)
    if ev.current_mbps is None:
        why = ev.notes.get(LOOKUP_CURRENT_SERVICE_SPEED, "not available")
        return SiteDecision(
            outcome=UNKNOWN,
            outcome_label=OUTCOME_LABELS[UNKNOWN],
            reason=f"{name}: the current service speed is unknown ({why}), so eligibility cannot be determined.",
            evidence_missing=[LOOKUP_CURRENT_SERVICE_SPEED],
            **base,
        )
    have = format_speed(ev.current_mbps)
    if requested_mbps == ev.current_mbps:
        return SiteDecision(
            outcome=ALREADY_AT_SPEED,
            outcome_label=OUTCOME_LABELS[ALREADY_AT_SPEED],
            reason=f"{name}: Already at requested speed ({have}).",
            **base,
        )
    if requested_mbps < ev.current_mbps:
        return SiteDecision(
            outcome=DOWNGRADE,
            outcome_label=OUTCOME_LABELS[DOWNGRADE],
            reason=f"{name}: {want} is lower than the current {have}. A downgrade is outside the requested upgrade.",
            **base,
        )
    limits = {COMPONENT_CIRCUIT: ev.circuit_mbps, COMPONENT_ROUTER: ev.router_mbps}
    short = {c: v for c, v in limits.items() if v is not None and v < requested_mbps}
    missing = [c for c, v in limits.items() if v is None]
    if short:
        component = min(short, key=lambda c: (short[c], c))
        limit = short[component]
        return SiteDecision(
            outcome=BLOCKED,
            outcome_label=OUTCOME_LABELS[BLOCKED],
            reason=(
                f"{name}: Hold. The {COMPONENT_LABELS[component]} supports {format_speed(limit)}, below the requested "
                f"{want}. The {COMPONENT_LABELS[component]} must be upgraded first."
            ),
            limiting_component=component,
            limiting_mbps=limit,
            evidence_missing=[f"{c}_capacity" for c in missing],
            **base,
        )
    if missing:
        lookups = [f"{c}_capacity" for c in missing]
        labels = " and ".join(f"{COMPONENT_LABELS[c]} capacity" for c in missing)
        return SiteDecision(
            outcome=BLOCKED,
            outcome_label=OUTCOME_LABELS[BLOCKED],
            reason=f"{name}: Hold. The {labels} could not be verified, so the upgrade to {want} cannot be prepared.",
            evidence_missing=lookups,
            **base,
        )
    if ev.service_id is None:
        return SiteDecision(
            outcome=UNKNOWN,
            outcome_label=OUTCOME_LABELS[UNKNOWN],
            reason=f"{name}: the existing service identifier is unknown, so no change can be prepared.",
            evidence_missing=["service_id"],
            **base,
        )
    return SiteDecision(
        outcome=ELIGIBLE,
        outcome_label=OUTCOME_LABELS[ELIGIBLE],
        reason=(
            f"{name}: Prepare a change from {have} to {want} on {ev.service_id}. Circuit {format_speed(ev.circuit_mbps)} "
            f"and router {format_speed(ev.router_mbps)} both support it."
        ),
        **base,
    )


# ---------------------------------------------------------------------------
# Proposal


def proposal_id_for(case_id: str, lines: list[dict]) -> str:
    canonical = json.dumps({"case_id": case_id, "lines": lines}, sort_keys=True, separators=(",", ":"))
    return "prop-" + hashlib.sha256(canonical.encode()).hexdigest()[:12]


def evaluate(case_id: str, sites: list[str], requested_mbps: int, results: list[dict]) -> dict:
    """Decide every requested site and build the proposal (or the zero-order result)."""
    evidence = evidence_from_results(sites, results)
    decisions = [decide_site(evidence[s], requested_mbps) for s in sites]
    lines = [
        {
            "site": d.site,
            "site_name": d.site_name,
            "service_id": d.service_id,
            "old_mbps": d.current_mbps,
            "new_mbps": d.requested_mbps,
        }
        for d in decisions
        if d.outcome == ELIGIBLE
    ]
    proposal = None
    if lines:
        proposal = {"proposal_id": proposal_id_for(case_id, lines), "case_id": case_id, "lines": lines}
    return {
        "requested_mbps": requested_mbps,
        "sites": list(sites),
        "decisions": [d.to_dict() for d in decisions],
        "proposal": proposal,
        "requires_approval": proposal is not None,
        "reasons": [d.reason for d in decisions],
        "order_count": len(lines),
    }


def order_request(case_id: str, proposal: dict, line: dict) -> dict:
    """The body for POST /orders, built only from the proposal line."""
    return {
        "case_id": case_id,
        "site": line["site"],
        "proposal_id": proposal["proposal_id"],
        "service_id": line["service_id"],
        "old_mbps": line["old_mbps"],
        "new_mbps": line["new_mbps"],
    }
