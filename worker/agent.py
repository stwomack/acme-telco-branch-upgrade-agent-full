"""The branch upgrade agent: definition, tool guard and structured interpretation.

This module runs inside Workflow code. It performs no I/O of its own: the
inventory tools it wraps are Activities (activity_as_tool) in the Worker, or
stub function tools in unit tests. The ToolLedger keeps the structured tool
results that the decision engine reads, and bounds what the model may do.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from agents import Agent, FunctionTool, Model, RunConfig, RunContextWrapper, Runner, Tool
from agents.exceptions import AgentsException, MaxTurnsExceeded
from pydantic import BaseModel, Field

from shared.constants import LOOKUP_CIRCUIT_CAPACITY, LOOKUP_CURRENT_SERVICE_SPEED, LOOKUP_ROUTER_CAPACITY
from worker.decision import RESULT_FAILED, RESULT_MISSING, RESULT_OK, RequestCheck, check_request, normalize_site

AGENT_NAME = "Branch upgrade agent"

TOOL_GET_CURRENT_SERVICE_SPEED = "get_current_service_speed"
TOOL_GET_CIRCUIT_CAPACITY = "get_circuit_capacity"
TOOL_GET_ROUTER_CAPACITY = "get_router_capacity"
TOOL_LOOKUPS = {
    TOOL_GET_CURRENT_SERVICE_SPEED: LOOKUP_CURRENT_SERVICE_SPEED,
    TOOL_GET_CIRCUIT_CAPACITY: LOOKUP_CIRCUIT_CAPACITY,
    TOOL_GET_ROUTER_CAPACITY: LOOKUP_ROUTER_CAPACITY,
}
INVENTORY_TOOL_NAMES = tuple(TOOL_LOOKUPS)

# Bounds on model tool use per agent run.
MAX_REPEATS_PER_LOOKUP = 2  # answered from the ledger, no new Activity
MAX_TOOL_CALLS = 12
MAX_TURNS = 16

TEST_BEHAVIORS_MARKER = "[rehearsal-test-behaviors:"

INSTRUCTIONS = """\
You are the branch upgrade agent for an Acme Telco Business service representative.
The representative asks whether a customer's branches can be upgraded to a
requested speed using the existing equipment. This customer has two branches:
St. Louis and Tulsa.

Steps:
1. Work out which branches the request names and the requested speed with its
   unit (Mbps or Gbps). Do not guess. If the branches or the speed are missing,
   or a branch is not one of this customer's, call no tools and set
   clarification_question.
2. For each requested branch, call get_current_service_speed,
   get_circuit_capacity and get_router_capacity once each. Pass the branch name
   as the site argument. Only query the requested branches.
3. Return the interpretation and a short summary of what each lookup returned.
   Report the numbers with units exactly as the tools returned them. If a
   lookup failed, say so.

You cannot submit orders or approve anything. The service representative
reviews the proposal that plain code prepares from the tool results."""


class CaseInterpretation(BaseModel):
    """What the model understood from the request, plus its explanation."""

    sites: list[str] = Field(description="Branch names named in the request, for example St. Louis or Tulsa")
    requested_speed: float | None = Field(description="The requested speed as a number, or null if missing")
    requested_unit: Literal["Mbps", "Gbps"] | None = Field(description="Unit of requested_speed, or null")
    summary: str = Field(description="Short explanation of the evidence each tool returned")
    clarification_question: str | None = Field(description="Question for the representative when the request is incomplete")


def build_instructions(test_behaviors: dict | None = None) -> str:
    if not test_behaviors:
        return INSTRUCTIONS
    return f"{INSTRUCTIONS}\n\n{TEST_BEHAVIORS_MARKER} {json.dumps(test_behaviors, sort_keys=True)}]"


def parse_test_behaviors(instructions: str | None) -> dict:
    if not instructions or TEST_BEHAVIORS_MARKER not in instructions:
        return {}
    tail = instructions.split(TEST_BEHAVIORS_MARKER, 1)[1].strip()
    if tail.endswith("]"):
        tail = tail[:-1]
    try:
        value = json.loads(tail)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


# ---------------------------------------------------------------------------
# Tool ledger


@dataclass
class ToolLedger:
    """Records every inventory tool invocation of one agent run and bounds them."""

    results: list[dict] = field(default_factory=list)  # one per Activity execution
    calls: list[dict] = field(default_factory=list)  # every model tool choice, in order
    repeats: dict[str, int] = field(default_factory=dict)
    rejected: list[dict] = field(default_factory=list)
    budget_exhausted: bool = False

    def total_calls(self) -> int:
        return len(self.calls)

    def executed(self, tool: str, site: str) -> dict | None:
        for r in self.results:
            if r["tool"] == tool and r["site"] == site:
                return r
        return None

    def to_dict(self) -> dict:
        return {
            "results": list(self.results),
            "calls": list(self.calls),
            "rejected": list(self.rejected),
            "budget_exhausted": self.budget_exhausted,
        }


def _tool_text(result: dict) -> str:
    """What the model sees for a recorded result."""
    return json.dumps({k: v for k, v in result.items() if k in ("site", "site_name", "lookup", "status", "value", "unit", "service_id", "detail")})


def parse_tool_output(tool: str, site: str, output: Any) -> dict:
    """Turn the raw tool output (a JSON string from the Activity) into a ledger result."""
    lookup = TOOL_LOOKUPS[tool]
    data: Any = output
    if isinstance(output, str):
        try:
            data = json.loads(output)
        except ValueError:
            data = None
    if not isinstance(data, dict):
        return {"tool": tool, "site": site, "lookup": lookup, "status": RESULT_FAILED, "value": None, "detail": "unreadable tool output"}
    status = data.get("status")
    if status not in (RESULT_OK, RESULT_MISSING):
        status = RESULT_FAILED
    value = data.get("value")
    if status != RESULT_OK or isinstance(value, bool) or not isinstance(value, int):
        value = None
        if status == RESULT_OK:
            status = RESULT_FAILED
    result = {
        "tool": tool,
        "site": site,
        "lookup": lookup,
        "status": status,
        "value": value,
        "unit": data.get("unit", "Mbps"),
    }
    for key in ("site_name", "service_id", "detail", "activity_id", "attempt"):
        if data.get(key) is not None:
            result[key] = data[key]
    return result


def guarded_tool(inner: FunctionTool, ledger: ToolLedger, on_result: Callable[[dict], None] | None = None) -> FunctionTool:
    """Wrap an inventory tool so arguments are validated, repeats are bounded
    and every result lands in the ledger. The wrapper itself does no I/O."""
    tool = inner.name
    if tool not in TOOL_LOOKUPS:
        raise ValueError(f"{tool} is not an inventory tool")

    async def on_invoke(ctx: RunContextWrapper[Any], raw_args: str) -> str:
        call = {"tool": tool, "arguments": raw_args}
        ledger.calls.append(call)
        try:
            args = json.loads(raw_args or "{}")
        except ValueError:
            args = None
        site_arg = args.get("site") if isinstance(args, dict) else None
        if not isinstance(site_arg, str) or not site_arg.strip() or set(args) != {"site"}:
            call["outcome"] = "rejected_arguments"
            ledger.rejected.append({"tool": tool, "arguments": raw_args, "reason": "invalid arguments"})
            return json.dumps({"error": "invalid_arguments", "detail": 'Expected {"site": "<branch name>"}.'})
        site = normalize_site(site_arg) or site_arg.strip()
        if ledger.total_calls() > MAX_TOOL_CALLS:
            ledger.budget_exhausted = True
            call["outcome"] = "budget_exhausted"
            return json.dumps({"error": "tool_budget_exhausted", "detail": "Stop calling tools and give your final answer."})
        previous = ledger.executed(tool, site)
        if previous is not None:
            key = f"{tool}:{site}"
            ledger.repeats[key] = ledger.repeats.get(key, 0) + 1
            if ledger.repeats[key] > MAX_REPEATS_PER_LOOKUP:
                ledger.budget_exhausted = True
                call["outcome"] = "repeat_refused"
                return json.dumps({"error": "repeat_refused", "detail": "This lookup is already done. Give your final answer."})
            call["outcome"] = "repeat_answered_from_record"
            return json.dumps({"note": "Already retrieved. No new lookup was made.", **json.loads(_tool_text(previous))})
        try:
            output = await inner.on_invoke_tool(ctx, json.dumps({"site": site_arg}))
            result = parse_tool_output(tool, site, output)
        except Exception as exc:  # Activity failed after its retries, or failed permanently
            result = {
                "tool": tool,
                "site": site,
                "lookup": TOOL_LOOKUPS[tool],
                "status": RESULT_FAILED,
                "value": None,
                "detail": _failure_detail(exc),
            }
        ledger.results.append(result)
        call["outcome"] = result["status"]
        if on_result is not None:
            on_result(result)
        return _tool_text(result)

    return FunctionTool(
        name=inner.name,
        description=inner.description,
        params_json_schema=inner.params_json_schema,
        on_invoke_tool=on_invoke,
        strict_json_schema=inner.strict_json_schema,
    )


def _failure_detail(exc: BaseException) -> str:
    """Most specific message from an exception chain (ActivityError wraps ApplicationError)."""
    messages = []
    cur: BaseException | None = exc
    while cur is not None and len(messages) < 5:
        text = str(cur).strip()
        if text:
            messages.append(text)
        cur = cur.__cause__
    return messages[-1] if messages else type(exc).__name__


# ---------------------------------------------------------------------------
# Agent and run


def build_agent(tools: list[Tool], model: str | Model | None = None, test_behaviors: dict | None = None) -> Agent:
    names = sorted(t.name for t in tools)
    if names != sorted(INVENTORY_TOOL_NAMES):
        raise ValueError(f"the agent takes exactly the three inventory tools, got {names}")
    return Agent(
        name=AGENT_NAME,
        instructions=build_instructions(test_behaviors),
        tools=list(tools),
        output_type=CaseInterpretation,
        model=model,
    )


def run_config() -> RunConfig:
    return RunConfig(
        workflow_name="branch-upgrade-case",
        tracing_disabled=True,
        trace_include_sensitive_data=False,
        tool_not_found_behavior="return_error_to_model",
    )


@dataclass
class AgentOutcome:
    status: Literal["ok", "clarification", "error"]
    interpretation: dict | None
    check: dict | None
    ledger: dict
    error: str | None = None
    model_calls: int = 0

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "interpretation": self.interpretation,
            "check": self.check,
            "ledger": self.ledger,
            "error": self.error,
            "model_calls": self.model_calls,
        }


def validate_interpretation(interp: CaseInterpretation) -> RequestCheck:
    speed = None
    if interp.requested_speed is not None and interp.requested_unit is not None:
        speed = f"{interp.requested_speed:g} {interp.requested_unit}"
    check = check_request(interp.sites, speed)
    if check.ok and interp.clarification_question:
        return RequestCheck(False, check.sites, check.requested_mbps, interp.clarification_question)
    return check


def _unknown_tool_calls(items: list[Any]) -> list[dict]:
    found = []
    for item in items:
        raw = getattr(item, "raw_item", None)
        name = getattr(raw, "name", None) if raw is not None else None
        if getattr(item, "type", None) == "tool_call_item" and name and name not in INVENTORY_TOOL_NAMES:
            found.append({"tool": name, "arguments": getattr(raw, "arguments", None), "reason": "unknown tool"})
    return found


async def run_agent(
    request_text: str,
    inner_tools: list[FunctionTool],
    *,
    model: str | Model | None = None,
    test_behaviors: dict | None = None,
    max_turns: int = MAX_TURNS,
    on_result: Callable[[dict], None] | None = None,
) -> AgentOutcome:
    """Run the agent once and validate its interpretation in plain code."""
    ledger = ToolLedger()
    tools = [guarded_tool(t, ledger, on_result) for t in inner_tools]
    agent = build_agent(tools, model=model, test_behaviors=test_behaviors)
    try:
        result = await Runner.run(agent, input=request_text, run_config=run_config(), max_turns=max_turns)
    except MaxTurnsExceeded:
        return AgentOutcome("error", None, None, ledger.to_dict(), "The agent exceeded its turn limit without a final answer.")
    except AgentsException as exc:
        return AgentOutcome("error", None, None, ledger.to_dict(), f"The agent stopped: {exc}")
    ledger.rejected.extend(_unknown_tool_calls(result.new_items))
    model_calls = len(result.raw_responses)
    interp = result.final_output
    if not isinstance(interp, CaseInterpretation):
        return AgentOutcome("error", None, None, ledger.to_dict(), "The agent returned no structured interpretation.", model_calls)
    check = validate_interpretation(interp)
    status = "ok" if check.ok else "clarification"
    if ledger.budget_exhausted and status == "ok":
        status = "error"
        return AgentOutcome(status, interp.model_dump(), check.to_dict(), ledger.to_dict(),
                            "The agent repeated tool calls beyond the allowed budget.", model_calls)
    return AgentOutcome(status, interp.model_dump(), check.to_dict(), ledger.to_dict(), None, model_calls)
