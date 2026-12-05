"""Case Workflow against the presenter's Temporal Service (unique task queue and ID prefix)."""

from __future__ import annotations

import asyncio
import dataclasses

import pytest
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment

from tests.workflow.conftest import (
    NO_FAULTS,
    history_activities,
    start_case,
    wait_for_status,
)
from worker import activities as acts
from worker.runtime import MODEL_PARAMS, MODEL_RETRY
from worker.workflow import INVENTORY_RETRY, INVENTORY_SCHEDULE_TO_CLOSE, INVENTORY_START_TO_CLOSE

STOP = {"awaiting_approval", "completed", "blocked", "error", "needs_clarification", "rejected"}
LOOKUP_TYPES = {"get_current_service_speed", "get_circuit_capacity", "get_router_capacity"}


def by_lookup(attempts: list[dict]) -> dict[tuple[str, str], list[dict]]:
    out: dict[tuple[str, str], list[dict]] = {}
    for a in attempts:
        out.setdefault((a["site"], a["lookup"]), []).append(a)
    return out


def test_retry_policy_numbers():
    assert INVENTORY_RETRY.maximum_attempts == 6
    assert INVENTORY_RETRY.initial_interval.total_seconds() == 3
    assert INVENTORY_RETRY.backoff_coefficient == 2
    assert INVENTORY_RETRY.maximum_interval.total_seconds() == 10
    assert INVENTORY_START_TO_CLOSE.total_seconds() == 5
    # Budget covers 3+6+10+10+10 s of backoff and six 5 s attempts.
    assert INVENTORY_SCHEDULE_TO_CLOSE.total_seconds() >= 39 + 6 * 5
    assert MODEL_PARAMS.start_to_close_timeout and MODEL_PARAMS.schedule_to_close_timeout
    assert MODEL_PARAMS.retry_policy is MODEL_RETRY and MODEL_RETRY.maximum_attempts == 4


async def test_a12_both_faults_retry_inside_one_activity(worker, app_client, task_queue, id_prefix, telecom_api):
    faulted_id, clean_id = id_prefix + "both-faults", id_prefix + "no-faults"
    faults = {**NO_FAULTS, "st_louis_current_speed": True, "tulsa_router_capacity": True}
    faulted = await start_case(app_client, task_queue, faulted_id, faults=faults)
    clean = await start_case(app_client, task_queue, clean_id)
    faulted_state, clean_state = await asyncio.gather(
        wait_for_status(faulted, STOP, timeout=150), wait_for_status(clean, STOP, timeout=60)
    )

    # Faulted case: four real 503s then one 200, SDK attempts 1 to 5, one Activity ID per lookup.
    assert faulted_state["status"] == "awaiting_approval", faulted_state
    rows = by_lookup(telecom_api.attempts(faulted_id))
    history = await history_activities(faulted)
    lookups_in_history = [h for h in history if h["type"] in LOOKUP_TYPES]
    assert len(lookups_in_history) == 6  # one Activity per lookup, retries are not new Activities
    for key in [("st-louis", "current_service_speed"), ("tulsa", "router_capacity")]:
        attempts = rows[key]
        assert [a["http_status"] for a in attempts] == [503, 503, 503, 503, 200], key
        assert [a["activity_attempt"] for a in attempts] == [1, 2, 3, 4, 5], key
        assert len({a["activity_id"] for a in attempts}) == 1, key
        assert all(a["case_id"] == faulted_id for a in attempts)
        started = [h for h in lookups_in_history if h["activity_id"] == attempts[0]["activity_id"]]
        assert len(started) == 1 and started[0]["attempt"] == 5
    for key, attempts in rows.items():
        if key not in [("st-louis", "current_service_speed"), ("tulsa", "router_capacity")]:
            assert [a["http_status"] for a in attempts] == [200], key

    # Correct evidence, built from recorded tool results.
    values = {(e["site"], e["lookup"]): e["value"] for e in faulted_state["evidence"]}
    assert values == {
        ("st-louis", "current_service_speed"): 50, ("st-louis", "circuit_capacity"): 1000, ("st-louis", "router_capacity"): 2000,
        ("tulsa", "current_service_speed"): 50, ("tulsa", "circuit_capacity"): 1000, ("tulsa", "router_capacity"): 100,
    }
    assert faulted_state["proposal"]["lines"] == [
        {"site": "st-louis", "site_name": "St. Louis", "service_id": "SVC-STL-40917", "old_mbps": 50, "new_mbps": 1000}
    ]
    assert [d["outcome"] for d in faulted_state["decisions"]] == ["eligible", "blocked"]

    # No extra model decision to retry: the model Activity count matches the fault-free case.
    model_faulted = [h for h in history if h["type"] == "invoke_model_activity"]
    model_clean = [h for h in await history_activities(clean) if h["type"] == "invoke_model_activity"]
    assert len(model_faulted) == len(model_clean) == faulted_state["model_calls"] == clean_state["model_calls"] == 7
    assert all(h["attempt"] == 1 for h in model_faulted)

    # Fault-off case: every lookup succeeds on its first request; counters isolated by case.
    clean_rows = by_lookup(telecom_api.attempts(clean_id))
    assert len(clean_rows) == 6
    for key, attempts in clean_rows.items():
        assert [(a["http_status"], a["request_number"], a["activity_attempt"]) for a in attempts] == [(200, 1, 1)], key

    for h in (faulted, clean):
        await h.terminate("test cleanup")
    assert telecom_api.orders(faulted_id)["orders"] == []


async def test_a7_exhausted_lookup_finishes_with_reason_and_zero_orders(worker, app_client, task_queue, id_prefix, telecom_api):
    case_id = id_prefix + "exhausted"
    faults = {**NO_FAULTS, "test_switches": {"always_unavailable": ["tulsa:router_capacity"]}}
    handle = await start_case(app_client, task_queue, case_id, request_text="Tulsa only at 100 Mbps", faults=faults)
    result = await asyncio.wait_for(handle.result(), timeout=150)
    assert result["status"] == "blocked"
    assert "router capacity could not be verified" in result["reason"]
    failed = [e for e in result["evidence"] if e["status"] == "failed"]
    assert len(failed) == 1 and failed[0]["lookup"] == "router_capacity" and "503" in failed[0]["detail"]
    rows = by_lookup(telecom_api.attempts(case_id))[("tulsa", "router_capacity")]
    assert [a["http_status"] for a in rows] == [503] * 6
    assert [a["activity_attempt"] for a in rows] == [1, 2, 3, 4, 5, 6]
    assert result["proposal"] is None and result["orders"] == []
    assert telecom_api.orders(case_id)["orders"] == []


async def test_a7_transient_model_failure_recovers(worker, app_client, task_queue, id_prefix):
    handle = await start_case(app_client, task_queue, id_prefix + "model-transient", request_text="Tulsa only at 100 Mbps",
                              test_behaviors={"transient_model_failures": 2})
    state = await wait_for_status(handle, STOP, timeout=60)
    assert state["status"] == "awaiting_approval"
    model = [h for h in await history_activities(handle) if h["type"] == "invoke_model_activity"]
    assert model[0]["attempt"] == 3 and all(h["attempt"] == 1 for h in model[1:])
    assert state["model_calls"] == 4
    await handle.terminate("test cleanup")


async def test_a7_permanent_model_failure_surfaces_reason(worker, app_client, task_queue, id_prefix, telecom_api):
    case_id = id_prefix + "model-dead"
    handle = await start_case(app_client, task_queue, case_id, request_text="Tulsa only at 100 Mbps",
                              test_behaviors={"model_always_fails": True})
    result = await asyncio.wait_for(handle.result(), timeout=60)
    assert result["status"] == "error"
    assert "model_always_fails" in result["reason"]
    assert result["orders"] == [] and telecom_api.orders(case_id)["orders"] == []


async def test_a7_repeated_tool_choices_bounded(worker, app_client, task_queue, id_prefix, telecom_api):
    case_id = id_prefix + "repeats"
    handle = await start_case(app_client, task_queue, case_id, request_text="Tulsa only at 100 Mbps",
                              test_behaviors={"repeat_tool": 3, "invalid_tool_name": True, "invalid_arguments": True})
    result = await asyncio.wait_for(handle.result(), timeout=60)
    assert result["status"] == "error" and "budget" in result["reason"]
    assert result["orders"] == [] and telecom_api.orders(case_id)["orders"] == []
    # Repeats were answered from the record: one HTTP request per lookup.
    assert len(telecom_api.attempts(case_id)) == 3
    reasons = {r["reason"] for r in result["rejected_tool_calls"]}
    assert reasons == {"unknown tool", "invalid arguments"}


async def test_clarification_makes_no_lookups(worker, app_client, task_queue, id_prefix, telecom_api):
    case_id = id_prefix + "clarify"
    handle = await start_case(app_client, task_queue, case_id, request_text="Upgrade Springfield to 1 Gbps")
    result = await asyncio.wait_for(handle.result(), timeout=60)
    assert result["status"] == "needs_clarification" and "Springfield" in result["reason"]
    assert telecom_api.attempts(case_id) == []


async def test_permanent_input_error_is_non_retryable(telecom_api, monkeypatch):
    monkeypatch.setenv("TELECOM_API_URL", telecom_api.base_url)
    env = ActivityEnvironment()
    env.info = dataclasses.replace(env.info, workflow_id="act-env-case", activity_id="act-9", attempt=2)
    with pytest.raises(ApplicationError) as err:
        await env.run(acts.get_router_capacity, "Springfield")
    assert err.value.non_retryable and err.value.type == acts.ERR_UNKNOWN_SITE

    # A 503 is a retryable failure of a distinct type; the request carried case, Activity ID and attempt.
    import httpx

    httpx.put(f"{telecom_api.base_url}/cases/act-env-case/faults", json={"tulsa_router_capacity": True})
    with pytest.raises(ApplicationError) as err:
        await env.run(acts.get_router_capacity, "Tulsa")
    assert not err.value.non_retryable and err.value.type == acts.ERR_SERVICE_UNAVAILABLE
    row = [a for a in telecom_api.attempts("act-env-case") if a["site"] == "tulsa"][-1]
    assert (row["activity_id"], row["activity_attempt"], row["http_status"]) == ("act-9", 2, 503)
