"""Activities: every call to the telecom API happens here.

One HTTP request per Activity attempt. HTTP client retries are disabled so the
Temporal Retry Policy is the only layer that retries. A 503 (or a connection
failure) raises a retryable error; permanent input errors raise a
non-retryable ApplicationError with a distinct type.
"""

from __future__ import annotations

import json
import os

import httpx
from temporalio import activity
from temporalio.exceptions import ApplicationError

from shared.config import load_settings
from worker.decision import normalize_site
from shared.constants import (
    ERROR_RECORD_UNAVAILABLE,
    ERROR_UNKNOWN_SITE,
    ERROR_VALUE_MISSING,
    HEADER_ACTIVITY_ATTEMPT,
    HEADER_ACTIVITY_ID,
    HEADER_CASE_ID,
)

# Non-retryable error types (matched by exact type name)
ERR_UNKNOWN_SITE = "UnknownSite"
ERR_INVALID_REQUEST = "InvalidRequest"
ERR_ORDER_CONFLICT = "OrderConflict"
NON_RETRYABLE_TYPES = [ERR_UNKNOWN_SITE, ERR_INVALID_REQUEST, ERR_ORDER_CONFLICT]

# Retryable error types
ERR_SERVICE_UNAVAILABLE = "ServiceUnavailable"
ERR_LOST_ORDER_RESPONSE = "LostOrderResponse"

HTTP_TIMEOUT = httpx.Timeout(4.0, connect=2.0)


def web_app_url() -> str:
    return os.environ.get("WEB_APP_URL") or load_settings().web_url


def telecom_api_url() -> str:
    return os.environ.get("TELECOM_API_URL") or load_settings().telecom_api_url


def _client() -> httpx.AsyncClient:
    # retries=0: the transport never retries; Temporal owns retries.
    return httpx.AsyncClient(base_url=telecom_api_url(), timeout=HTTP_TIMEOUT, transport=httpx.AsyncHTTPTransport(retries=0))


def _headers() -> dict[str, str]:
    info = activity.info()
    return {
        HEADER_CASE_ID: info.workflow_id or "",
        HEADER_ACTIVITY_ID: info.activity_id,
        HEADER_ACTIVITY_ATTEMPT: str(info.attempt),
    }


async def _lookup(site_arg: str, path: str, lookup: str) -> str:
    info = activity.info()
    site = normalize_site(site_arg) or site_arg.strip()
    try:
        async with _client() as http:
            resp = await http.get(f"/inventory/sites/{site}/{path}", headers=_headers())
    except httpx.TransportError as exc:
        raise ApplicationError(f"telecom API unreachable: {exc!r}", type=ERR_SERVICE_UNAVAILABLE) from exc
    meta = {"site": site, "lookup": lookup, "activity_id": info.activity_id, "attempt": info.attempt}
    if resp.status_code == 503:
        raise ApplicationError(
            f"HTTP 503 from {lookup} for {site} on attempt {info.attempt}", type=ERR_SERVICE_UNAVAILABLE
        )
    body = _json(resp)
    if resp.status_code == 200:
        result = {**meta, "site": body.get("site", site), "site_name": body.get("site_name"), "status": "ok",
                  "value": body.get("value"), "unit": body.get("unit", "Mbps")}
        if body.get("service_id"):
            result["service_id"] = body["service_id"]
        return json.dumps(result)
    error = body.get("error")
    if resp.status_code == 404 and error in (ERROR_RECORD_UNAVAILABLE, ERROR_VALUE_MISSING):
        detail = "record unavailable" if error == ERROR_RECORD_UNAVAILABLE else "value missing"
        return json.dumps({**meta, "status": "missing", "value": None, "detail": detail})
    if resp.status_code == 404 and error == ERROR_UNKNOWN_SITE:
        raise ApplicationError(f"{site} is not a site on this account", type=ERR_UNKNOWN_SITE, non_retryable=True)
    if 400 <= resp.status_code < 500:
        raise ApplicationError(f"HTTP {resp.status_code} {error or ''}".strip(), type=ERR_INVALID_REQUEST, non_retryable=True)
    raise ApplicationError(f"HTTP {resp.status_code} from {lookup}", type=ERR_SERVICE_UNAVAILABLE)


def _json(resp: httpx.Response) -> dict:
    try:
        value = resp.json()
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


@activity.defn
async def get_current_service_speed(site: str) -> str:
    """Read the subscribed speed on the branch's existing service record, in Mbps, and its service identifier."""
    return await _lookup(site, "current-service-speed", "current_service_speed")


@activity.defn
async def get_circuit_capacity(site: str) -> str:
    """Read the carrier circuit's connection limit for the branch, in Mbps."""
    return await _lookup(site, "circuit-capacity", "circuit_capacity")


@activity.defn
async def get_router_capacity(site: str) -> str:
    """Read the installed router's throughput limit for the branch, in Mbps."""
    return await _lookup(site, "router-capacity", "router_capacity")


INVENTORY_ACTIVITIES = [get_current_service_speed, get_circuit_capacity, get_router_capacity]


@activity.defn
async def register_case(case_id: str, faults: dict) -> dict:
    """Store the case's fault choices in the telecom API (idempotent PUT)."""
    try:
        async with _client() as http:
            resp = await http.put(f"/cases/{case_id}/faults", json=faults)
    except httpx.TransportError as exc:
        raise ApplicationError(f"telecom API unreachable: {exc!r}", type=ERR_SERVICE_UNAVAILABLE) from exc
    if resp.status_code == 200:
        return _json(resp).get("faults", {})
    if 400 <= resp.status_code < 500:
        raise ApplicationError(f"fault registration refused: HTTP {resp.status_code} {resp.text}", type=ERR_INVALID_REQUEST, non_retryable=True)
    raise ApplicationError(f"HTTP {resp.status_code} registering case", type=ERR_SERVICE_UNAVAILABLE)


@activity.defn
async def submit_order(order: dict) -> dict:
    """Submit one change order. A replay of the same key returns the original receipt."""
    info = activity.info()
    headers = {HEADER_ACTIVITY_ID: info.activity_id, HEADER_ACTIVITY_ATTEMPT: str(info.attempt)}
    try:
        async with _client() as http:
            resp = await http.post("/orders", json=order, headers=headers)
    except httpx.TransportError as exc:
        raise ApplicationError(f"telecom API unreachable: {exc!r}", type=ERR_SERVICE_UNAVAILABLE) from exc
    body = _json(resp)
    if resp.status_code in (200, 201):
        return {**body["receipt"], "outcome": body.get("outcome"), "attempt": info.attempt}
    if resp.status_code == 503:
        kind = ERR_LOST_ORDER_RESPONSE if body.get("error") == "lost_order_response" else ERR_SERVICE_UNAVAILABLE
        raise ApplicationError(f"HTTP 503 {body.get('error', '')} on attempt {info.attempt}".strip(), type=kind)
    if resp.status_code == 409:
        raise ApplicationError(f"order conflict for {body.get('order_key')}", type=ERR_ORDER_CONFLICT, non_retryable=True)
    if 400 <= resp.status_code < 500:
        raise ApplicationError(f"order refused: HTTP {resp.status_code} {body}", type=ERR_INVALID_REQUEST, non_retryable=True)
    raise ApplicationError(f"HTTP {resp.status_code} submitting order", type=ERR_SERVICE_UNAVAILABLE)


@activity.defn
async def publish_case_state(state: dict) -> dict:
    """Post the Workflow's latest state to the web app's cases projection.

    A 404 means the web app has no record of this case (for example a case
    started outside the web app); that is permanent and not retried.
    """
    case_id = state.get("case_id") or activity.info().workflow_id
    try:
        async with httpx.AsyncClient(base_url=web_app_url(), timeout=HTTP_TIMEOUT, transport=httpx.AsyncHTTPTransport(retries=0)) as http:
            resp = await http.post(f"/internal/cases/{case_id}/state", json=state)
    except httpx.TransportError as exc:
        raise ApplicationError(f"web app unreachable: {exc!r}", type=ERR_SERVICE_UNAVAILABLE) from exc
    if resp.status_code == 200:
        return _json(resp)
    if resp.status_code in (404, 422):
        raise ApplicationError(f"web app refused state: HTTP {resp.status_code}", type=ERR_INVALID_REQUEST, non_retryable=True)
    raise ApplicationError(f"HTTP {resp.status_code} from web app", type=ERR_SERVICE_UNAVAILABLE)
