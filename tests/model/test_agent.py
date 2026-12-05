"""The agent outside Temporal with stub tools and the scripted rehearsal model."""

import json
import socket

import pytest
from agents import FunctionTool, set_tracing_disabled

from shared.fixtures import SITES
from worker.agent import (
    INSTRUCTIONS,
    INVENTORY_TOOL_NAMES,
    MAX_REPEATS_PER_LOOKUP,
    build_agent,
    run_agent,
)
from worker.decision import evaluate, normalize_site
from worker.rehearsal import (
    REHEARSAL_MODEL_NAME,
    RehearsalTransientModelError,
    ScriptedModel,
    interpret_request,
    scripted_model_provider,
)

FEATURED = (
    "My customer wants 1 Gbps at their St. Louis and Tulsa branches. Which sites can we upgrade "
    "using their existing equipment? Prepare the eligible orders for my review."
)

FIELDS = {
    "get_current_service_speed": "subscribed_mbps",
    "get_circuit_capacity": "circuit_limit_mbps",
    "get_router_capacity": "router_limit_mbps",
}


class StubInventory:
    """Stub tools with the real names and schema, answering from the fixtures."""

    def __init__(self, missing=(), failing=()):
        self.missing = set(missing)  # {(tool, site_id)}
        self.failing = set(failing)
        self.invocations: list[tuple[str, str]] = []

    def tools(self) -> list[FunctionTool]:
        return [self._tool(name) for name in INVENTORY_TOOL_NAMES]

    def _tool(self, name: str) -> FunctionTool:
        async def invoke(ctx, raw: str) -> str:
            site_arg = json.loads(raw)["site"]
            site_id = normalize_site(site_arg)
            self.invocations.append((name, site_id or site_arg))
            if site_id is None:
                raise RuntimeError(f"unknown site {site_arg}")
            if (name, site_id) in self.failing:
                raise RuntimeError("lookup failed after 6 attempts: HTTP 503")
            site = SITES[site_id]
            lookup = name.removeprefix("get_")
            if (name, site_id) in self.missing:
                return json.dumps({"site": site_id, "lookup": lookup, "status": "missing", "value": None, "detail": "record unavailable"})
            body = {"site": site_id, "site_name": site.name, "lookup": lookup, "status": "ok",
                    "value": getattr(site, FIELDS[name]), "unit": "Mbps"}
            if name == "get_current_service_speed":
                body["service_id"] = site.service_id
            return json.dumps(body)

        return FunctionTool(
            name=name,
            description=f"Read {name.removeprefix('get_').replace('_', ' ')} for a branch.",
            params_json_schema={
                "type": "object",
                "properties": {"site": {"type": "string"}},
                "required": ["site"],
                "additionalProperties": False,
            },
            on_invoke_tool=invoke,
        )


@pytest.fixture(autouse=True)
def _no_key_no_tracing(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    set_tracing_disabled(True)


async def run(text, inv=None, behaviors=None, model=None):
    inv = inv or StubInventory()
    outcome = await run_agent(text, inv.tools(), model=model or ScriptedModel(), test_behaviors=behaviors)
    return outcome, inv


def decide(outcome, case_id="case-1"):
    check = outcome.check
    return evaluate(case_id, check["sites"], check["requested_mbps"], outcome.ledger["results"])


def test_agent_has_only_the_three_inventory_tools():
    agent = build_agent(StubInventory().tools(), model=ScriptedModel())
    names = sorted(t.name for t in agent.tools)
    assert names == ["get_circuit_capacity", "get_current_service_speed", "get_router_capacity"]
    assert not any("order" in n or "approv" in n for n in names)
    with pytest.raises(ValueError):
        build_agent(StubInventory().tools()[:2], model=ScriptedModel())
    assert "cannot submit orders" in INSTRUCTIONS


async def test_featured_request():
    outcome, inv = await run(FEATURED)
    assert outcome.status == "ok", outcome.error
    assert outcome.check["sites"] == ["st-louis", "tulsa"]
    assert outcome.check["requested_mbps"] == 1000
    assert outcome.interpretation["requested_unit"] == "Gbps"
    assert sorted(inv.invocations) == sorted((t, s) for s in ("st-louis", "tulsa") for t in INVENTORY_TOOL_NAMES)
    assert "Tulsa: subscribed 50 Mbps, circuit limit 1,000 Mbps, router limit 100 Mbps." in outcome.interpretation["summary"]
    result = decide(outcome)
    assert [d["outcome"] for d in result["decisions"]] == ["eligible", "blocked"]
    assert result["proposal"]["lines"][0]["service_id"] == SITES["st-louis"].service_id
    assert outcome.model_calls == 7


@pytest.mark.parametrize(
    "text,sites,mbps",
    [
        ("Can Tulsa go to 100 Mbps on the current gear?", ["tulsa"], 100),
        ("Please check whether the Tulsa branch could run at 100mbps with what it has today.", ["tulsa"], 100),
        ("Upgrade St. Louis to 2 Gbps", ["st-louis"], 2000),
        ("What about saint louis at 50 Mbps?", ["st-louis"], 50),
        ("Tulsa and St Louis, both to 1,000 Mbps please", ["tulsa", "st-louis"], 1000),
        ("Customer asks for 1 gig at STL", ["st-louis"], 1000),
    ],
)
async def test_paraphrases_and_units(text, sites, mbps):
    outcome, inv = await run(text)
    assert outcome.status == "ok", outcome.error
    assert outcome.check["sites"] == sites
    assert outcome.check["requested_mbps"] == mbps
    assert {s for _, s in inv.invocations} == set(sites)


async def test_tulsa_only_queries_only_tulsa_and_qualifies():
    outcome, inv = await run("Tulsa only at 100 Mbps")
    assert {s for _, s in inv.invocations} == {"tulsa"}
    result = decide(outcome)
    assert result["decisions"][0]["outcome"] == "eligible"
    assert result["proposal"]["lines"][0]["new_mbps"] == 100


@pytest.mark.parametrize(
    "text",
    [
        "Upgrade both branches please",  # no sites by name, no speed
        "Upgrade Tulsa please",  # missing speed
        "Upgrade the branches to 1 Gbps",  # missing sites
        "Upgrade Springfield to 1 Gbps",  # unsupported site
        "Upgrade Tulsa and Springfield to 1 Gbps",  # one unsupported site
    ],
)
async def test_incomplete_requests_need_clarification(text):
    outcome, inv = await run(text)
    assert outcome.status == "clarification"
    assert outcome.check["ok"] is False and outcome.check["clarification"]
    assert inv.invocations == []


async def test_model_saying_clarification_is_respected_even_if_valid():
    # Validation in plain code rejects what the model marks as needing a question.
    from worker.agent import CaseInterpretation, validate_interpretation

    interp = CaseInterpretation(sites=["Tulsa"], requested_speed=100, requested_unit="Mbps", summary="", clarification_question="Which Tulsa circuit?")
    assert validate_interpretation(interp).ok is False
    bad = CaseInterpretation(sites=["Tulsa"], requested_speed=-5, requested_unit="Mbps", summary="", clarification_question=None)
    assert validate_interpretation(bad).ok is False


async def test_missing_record_flows_to_unknown():
    inv = StubInventory(missing={("get_current_service_speed", "st-louis")})
    outcome, _ = await run("St. Louis at 1 Gbps", inv)
    assert outcome.status == "ok"
    assert decide(outcome)["decisions"][0]["outcome"] == "unknown"
    assert "unavailable" in outcome.interpretation["summary"]


async def test_exhausted_lookup_recorded_with_visible_reason_and_zero_orders():
    inv = StubInventory(failing={("get_router_capacity", "tulsa")})
    outcome, _ = await run("Tulsa at 100 Mbps", inv)
    failed = [r for r in outcome.ledger["results"] if r["status"] == "failed"]
    assert failed and "HTTP 503" in failed[0]["detail"]
    result = decide(outcome)
    assert result["order_count"] == 0 and result["proposal"] is None
    assert "could not be verified" in result["decisions"][0]["reason"]


async def test_bounded_repeat_answered_from_record():
    outcome, inv = await run("Tulsa at 100 Mbps", behaviors={"repeat_tool": 1})
    assert outcome.status == "ok"
    assert inv.invocations.count(("get_current_service_speed", "tulsa")) == 1  # no new lookup
    assert [c["outcome"] for c in outcome.ledger["calls"]].count("repeat_answered_from_record") == 1


async def test_excess_repeats_refused_and_surface_reason():
    outcome, inv = await run("Tulsa at 100 Mbps", behaviors={"repeat_tool": MAX_REPEATS_PER_LOOKUP + 1})
    assert inv.invocations.count(("get_current_service_speed", "tulsa")) == 1
    assert outcome.status == "error"
    assert "budget" in outcome.error
    assert "repeat_refused" in [c["outcome"] for c in outcome.ledger["calls"]]


async def test_invalid_tool_name_rejected_and_run_recovers():
    outcome, inv = await run("Tulsa at 100 Mbps", behaviors={"invalid_tool_name": True})
    assert outcome.status == "ok"
    assert {"tool": "submit_order", "arguments": '{"site": "Tulsa"}', "reason": "unknown tool"} in outcome.ledger["rejected"]
    assert decide(outcome)["decisions"][0]["outcome"] == "eligible"


async def test_invalid_arguments_rejected_without_lookup():
    outcome, inv = await run("Tulsa at 100 Mbps", behaviors={"invalid_arguments": True})
    assert outcome.status == "ok"
    assert outcome.ledger["rejected"][0]["reason"] == "invalid arguments"
    assert len(inv.invocations) == 3


async def test_transient_model_failure_raises_retryable_error_outside_temporal():
    model = ScriptedModel()
    with pytest.raises(RehearsalTransientModelError):
        await run("Tulsa at 100 Mbps", model=model, behaviors={"transient_model_failures": 1})
    outcome, _ = await run("Tulsa at 100 Mbps", model=model, behaviors={"transient_model_failures": 1})
    assert outcome.status == "ok"


async def test_permanent_model_failure_raises():
    with pytest.raises(Exception, match="model_always_fails"):
        await run("Tulsa at 100 Mbps", behaviors={"model_always_fails": True})


async def test_max_turns_surfaces_reason():
    inv = StubInventory()
    outcome = await run_agent(FEATURED, inv.tools(), model=ScriptedModel(), max_turns=2)
    assert outcome.status == "error" and "turn limit" in outcome.error


def test_interpret_request_echo():
    assert interpret_request(FEATURED) == {"sites": ["St. Louis", "Tulsa"], "other_places": [], "speed": 1.0, "unit": "Gbps"}


def test_provider_returns_scripted_model():
    provider = scripted_model_provider()
    assert isinstance(provider.get_model(REHEARSAL_MODEL_NAME), ScriptedModel)
    assert isinstance(provider.get_model(None), ScriptedModel)


async def test_rehearsal_makes_no_openai_connection(monkeypatch):
    attempted: list[str] = []
    real_getaddrinfo = socket.getaddrinfo
    real_connect = socket.socket.connect

    def record_getaddrinfo(host, *args, **kwargs):
        attempted.append(str(host))
        return real_getaddrinfo(host, *args, **kwargs)

    def record_connect(self, address):
        attempted.append(str(address))
        return real_connect(self, address)

    monkeypatch.setattr(socket, "getaddrinfo", record_getaddrinfo)
    monkeypatch.setattr(socket.socket, "connect", record_connect)
    monkeypatch.delenv("OPENAI_AGENTS_DISABLE_TRACING", raising=False)
    # Rely only on the rehearsal run config, not on the global switch the fixture sets.
    set_tracing_disabled(False)

    outcome, _ = await run(FEATURED)
    assert outcome.status == "ok"
    from agents.tracing import get_trace_provider

    get_trace_provider().force_flush()
    assert not [a for a in attempted if "openai" in a]
    assert attempted == []
