"""Scripted rehearsal model: a deterministic stand-in at the model-call boundary.

It implements the OpenAI Agents SDK Model interface and is handed to the
Worker's OpenAIAgentsPlugin through model_provider, so rehearsal runs the same
Workflow, Agent, Activity-backed tools, approval and order paths as live mode.

Each response is derived only from the conversation input (the request text,
earlier tool calls and their real outputs), so a Worker restart or an Activity
retry produces the same next step. It needs no API key and makes no network
calls.
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from typing import Any

from agents import Model, ModelProvider, ModelResponse
from temporalio.openai_agents.testing import ResponseBuilders, TestModelProvider

from shared.modes import REHEARSAL_MODEL_NAME  # noqa: F401
from worker.agent import (
    TOOL_GET_CIRCUIT_CAPACITY,
    TOOL_GET_CURRENT_SERVICE_SPEED,
    TOOL_GET_ROUTER_CAPACITY,
    parse_test_behaviors,
)


TOOL_ORDER = (TOOL_GET_CURRENT_SERVICE_SPEED, TOOL_GET_CIRCUIT_CAPACITY, TOOL_GET_ROUTER_CAPACITY)

# Recognized branch names in request text, in the order they are checked.
_SITE_PATTERNS = [
    ("St. Louis", re.compile(r"\b(st\.?|saint)\s*louis\b|\bstl\b", re.IGNORECASE)),
    ("Tulsa", re.compile(r"\btulsa\b", re.IGNORECASE)),
]
# Place names that are not this customer's branches, so the script asks instead of guessing.
_OTHER_PLACE = re.compile(r"\b(springfield|denver|dallas|chicago|austin|boston|seattle|phoenix)\b", re.IGNORECASE)
_SPEED = re.compile(r"(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*(gbps|gbit/s|gb/s|gig\b|g\b|mbps|mbit/s|mb/s|meg\b|m\b)", re.IGNORECASE)


class RehearsalTransientModelError(Exception):
    """Injected failure for a test-only behavior. Retryable by the model Activity."""


class RehearsalPermanentModelError(Exception):
    """Injected failure that never recovers."""


def interpret_request(text: str) -> dict:
    """Find branch names and the requested speed in free text."""
    found: list[tuple[int, str]] = []
    for name, pattern in _SITE_PATTERNS:
        m = pattern.search(text)
        if m:
            found.append((m.start(), name))
    sites = [name for _, name in sorted(found)]
    other = [m.group(1).title() for m in _OTHER_PLACE.finditer(text)]
    speed = unit = None
    m = _SPEED.search(text)
    if m:
        speed = float(m.group(1).replace(",", ""))
        unit = "Gbps" if m.group(2).lower().startswith("g") else "Mbps"
    return {"sites": sites, "other_places": other, "speed": speed, "unit": unit}


def _get(item: Any, key: str) -> Any:
    if isinstance(item, dict):
        return item.get(key)
    return getattr(item, key, None)


def _first_user_text(items: list[Any]) -> str:
    for item in items:
        if _get(item, "role") == "user":
            content = _get(item, "content")
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                return " ".join(str(_get(c, "text") or "") for c in content)
    return ""


def _transcript(input: str | list[Any]) -> tuple[str, list[dict], dict[str, str]]:
    """Return (request text, tool calls made so far, call_id -> output)."""
    if isinstance(input, str):
        return input, [], {}
    calls, outputs = [], {}
    for item in input:
        kind = _get(item, "type")
        if kind == "function_call":
            calls.append({"name": _get(item, "name"), "arguments": _get(item, "arguments"), "call_id": _get(item, "call_id")})
        elif kind == "function_call_output":
            out = _get(item, "output")
            outputs[_get(item, "call_id")] = out if isinstance(out, str) else json.dumps(out)
    return _first_user_text(input), calls, outputs


def _loads(text: str | None) -> dict:
    try:
        value = json.loads(text or "")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _fmt(value: Any) -> str:
    return f"{value:,} Mbps" if isinstance(value, int) else "unavailable"


class ScriptedModel(Model):
    """Plans tool calls for each requested branch, then returns the interpretation."""

    def __init__(self) -> None:
        self._local_calls: dict[str, int] = {}  # only used outside an Activity
        self.calls = 0

    async def get_response(
        self,
        system_instructions: str | None,
        input: str | list[Any],
        model_settings: Any,
        tools: list[Any],
        output_schema: Any,
        handoffs: list[Any],
        tracing: Any,
        **kwargs: Any,
    ) -> ModelResponse:
        self.calls += 1
        behaviors = parse_test_behaviors(system_instructions)
        text, calls, outputs = _transcript(input)
        self._inject_failures(behaviors, text, calls)
        tool_names = {_get(t, "name") for t in tools}

        interp = interpret_request(text)
        needs_question = self._clarification(interp)
        if needs_question:
            return self._final(interp, summary="No lookups were made.", question=needs_question)

        done = {(c["name"], _loads(c["arguments"]).get("site")) for c in calls}
        names_used = [c["name"] for c in calls]

        # Test-only misbehaviors, each issued once before the normal plan.
        if behaviors.get("invalid_tool_name") and "submit_order" not in names_used:
            return self._call("submit_order", {"site": interp["sites"][0]}, len(calls))
        if behaviors.get("invalid_arguments") and not any(_loads(c["arguments"]).get("branch") for c in calls):
            return self._call(TOOL_GET_ROUTER_CAPACITY, {"branch": 42}, len(calls))

        for site in interp["sites"]:
            for tool in TOOL_ORDER:
                if tool in tool_names and (tool, site) not in done:
                    return self._call(tool, {"site": site}, len(calls))

        repeat = int(behaviors.get("repeat_tool", 0) or 0)
        if repeat:
            first_site = interp["sites"][0]
            prior = sum(1 for c in calls if c["name"] == TOOL_GET_CURRENT_SERVICE_SPEED and _loads(c["arguments"]).get("site") == first_site)
            if prior <= repeat:
                return self._call(TOOL_GET_CURRENT_SERVICE_SPEED, {"site": first_site}, len(calls))

        return self._final(interp, summary=self._summary(interp["sites"], calls, outputs))

    def stream_response(self, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        raise NotImplementedError("the scripted rehearsal model does not stream")

    # -- helpers ------------------------------------------------------------

    def _inject_failures(self, behaviors: dict, text: str, calls: list[dict]) -> None:
        if behaviors.get("model_always_fails"):
            raise RehearsalPermanentModelError("scripted model failure (test behavior model_always_fails)")
        n = int(behaviors.get("transient_model_failures", 0) or 0)
        if n <= 0 or calls:
            return
        attempt = _activity_attempt()
        if attempt is None:
            key = text
            self._local_calls[key] = self._local_calls.get(key, 0) + 1
            attempt = self._local_calls[key]
        if attempt <= n:
            raise RehearsalTransientModelError(f"scripted transient model failure {attempt} of {n}")

    @staticmethod
    def _clarification(interp: dict) -> str | None:
        problems = []
        if interp["other_places"]:
            problems.append(f"{', '.join(interp['other_places'])} is not one of this customer's branches (St. Louis, Tulsa).")
        if not interp["sites"] and not interp["other_places"]:
            problems.append("Which branches should I check, St. Louis, Tulsa or both?")
        if interp["speed"] is None:
            problems.append("What speed does the customer want, for example 1 Gbps or 100 Mbps?")
        return " ".join(problems) or None

    @staticmethod
    def _call(name: str, args: dict, n: int) -> ModelResponse:
        call_id = f"call_{n + 1:02d}_{name}"
        return ResponseBuilders.tool_call(json.dumps(args), name, call_id=call_id, item_id=f"fc_{n + 1:02d}")

    @staticmethod
    def _final(interp: dict, *, summary: str, question: str | None = None) -> ModelResponse:
        body = {
            "sites": interp["sites"] + interp["other_places"],
            "requested_speed": interp["speed"],
            "requested_unit": interp["unit"],
            "summary": summary,
            "clarification_question": question,
        }
        return ResponseBuilders.output_message(json.dumps(body))

    @staticmethod
    def _summary(sites: list[str], calls: list[dict], outputs: dict[str, str]) -> str:
        parts = []
        for site in sites:
            values: dict[str, str] = {}
            for c in calls:
                if _loads(c["arguments"]).get("site") != site:
                    continue
                out = _loads(outputs.get(c["call_id"]))
                if c["name"] in values and out.get("note"):
                    continue
                if out.get("status") == "ok":
                    values[c["name"]] = _fmt(out.get("value"))
                else:
                    values[c["name"]] = f"unavailable ({out.get('detail') or out.get('error') or 'no result'})"
            parts.append(
                f"{site}: subscribed {values.get(TOOL_GET_CURRENT_SERVICE_SPEED, 'not checked')}, "
                f"circuit limit {values.get(TOOL_GET_CIRCUIT_CAPACITY, 'not checked')}, "
                f"router limit {values.get(TOOL_GET_ROUTER_CAPACITY, 'not checked')}."
            )
        return " ".join(parts)


def _activity_attempt() -> int | None:
    try:
        from temporalio import activity

        return activity.info().attempt
    except Exception:
        return None


def scripted_model_provider() -> ModelProvider:
    """The provider passed to OpenAIAgentsPlugin(model_provider=...) in rehearsal."""
    return TestModelProvider(ScriptedModel())
