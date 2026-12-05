"""Fictional telecom API: inventory lookups, per-case faults and attempt logs."""

from __future__ import annotations

import os

from fastapi import Body, FastAPI, Header
from fastapi.responses import JSONResponse

from services.telecom.store import ORDER_FIELDS, TelecomStore, fault_applies, list_orders, submit_order
from shared.constants import (
    ERROR_LOOKUP_FAULT,
    ERROR_MISSING_CASE_ID,
    ERROR_RECORD_UNAVAILABLE,
    ERROR_UNKNOWN_SITE,
    ERROR_VALUE_MISSING,
    FAULT_FAILURES_BEFORE_SUCCESS,
    LOOKUP_CIRCUIT_CAPACITY,
    LOOKUP_CURRENT_SERVICE_SPEED,
    LOOKUP_ROUTER_CAPACITY,
)
from shared.fixtures import UNIT, find_site

LOOKUP_PATHS = {
    "current-service-speed": LOOKUP_CURRENT_SERVICE_SPEED,
    "circuit-capacity": LOOKUP_CIRCUIT_CAPACITY,
    "router-capacity": LOOKUP_ROUTER_CAPACITY,
}

TEST_SWITCHES_ENV = "TELECOM_ENABLE_TEST_SWITCHES"


def _fixture_value(site_id: str, lookup: str) -> int:
    site = find_site(site_id)
    assert site is not None
    return {
        LOOKUP_CURRENT_SERVICE_SPEED: site.subscribed_mbps,
        LOOKUP_CIRCUIT_CAPACITY: site.circuit_limit_mbps,
        LOOKUP_ROUTER_CAPACITY: site.router_limit_mbps,
    }[lookup]


def _decide(site_id: str, lookup: str):
    def decide(faults: dict, request_number: int):
        if find_site(site_id) is None:
            return 404, ERROR_UNKNOWN_SITE, None
        if fault_applies(faults, site_id, lookup) and request_number <= FAULT_FAILURES_BEFORE_SUCCESS:
            return 503, ERROR_LOOKUP_FAULT, None
        switches = faults.get("test_switches") or {}
        if f"{site_id}:{lookup}" in switches.get("always_unavailable", []):
            return 503, ERROR_LOOKUP_FAULT, None
        if lookup == LOOKUP_CURRENT_SERVICE_SPEED and site_id in switches.get("unavailable_current_speed", []):
            return 404, ERROR_RECORD_UNAVAILABLE, None
        if f"{site_id}:{lookup}" in switches.get("missing_capacity", []):
            return 404, ERROR_VALUE_MISSING, None
        return 200, "ok", _fixture_value(site_id, lookup)

    return decide


def create_app(store: TelecomStore, *, enable_test_switches: bool | None = None) -> FastAPI:
    if enable_test_switches is None:
        enable_test_switches = os.environ.get(TEST_SWITCHES_ENV) == "1"
    app = FastAPI(title="Fictional telecom API", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store = store

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "service": "telecom-api"}

    @app.put("/cases/{case_id}/faults")
    def put_faults(case_id: str, body: dict = Body(default_factory=dict)):
        if body.get("test_switches") and not enable_test_switches:
            return JSONResponse(
                {"error": "test_switches_disabled", "detail": f"set {TEST_SWITCHES_ENV}=1 to use test switches"},
                status_code=400,
            )
        return {"case_id": case_id, "faults": store.set_faults(case_id, body)}

    @app.get("/cases/{case_id}/faults")
    def get_faults(case_id: str) -> dict:
        return {"case_id": case_id, "faults": store.get_faults(case_id)}

    @app.get("/cases/{case_id}/inventory-attempts")
    def inventory_attempts(case_id: str) -> dict:
        attempts = store.list_attempts(case_id)
        return {"case_id": case_id, "count": len(attempts), "attempts": attempts}

    @app.post("/orders")
    def post_order(
        body: dict = Body(...),
        x_activity_id: str | None = Header(default=None),
        x_activity_attempt: str | None = Header(default=None),
    ):
        missing = [k for k in ("case_id", "site", "proposal_id", *ORDER_FIELDS) if body.get(k) in (None, "")]
        if missing:
            return JSONResponse({"error": "invalid_order", "missing": missing}, status_code=422)
        site = find_site(body["site"])
        if site is None:
            return JSONResponse({"error": ERROR_UNKNOWN_SITE, "site": body["site"]}, status_code=404)
        if body["service_id"] != site.service_id:
            return JSONResponse({"error": "invalid_order", "detail": "service_id does not match the site"}, status_code=422)
        try:
            old_mbps, new_mbps = int(body["old_mbps"]), int(body["new_mbps"])
        except (TypeError, ValueError):
            return JSONResponse({"error": "invalid_order", "detail": "speeds must be integers"}, status_code=422)
        try:
            attempt = int(x_activity_attempt) if x_activity_attempt else None
        except ValueError:
            attempt = None
        result = submit_order(
            store,
            case_id=str(body["case_id"]),
            site=site.site_id,
            proposal_id=str(body["proposal_id"]),
            contents={"service_id": site.service_id, "old_mbps": old_mbps, "new_mbps": new_mbps},
            activity_id=x_activity_id,
            activity_attempt=attempt,
        )
        meta = {"order_key": result["order_key"], "attempt_number": result["attempt_number"], "outcome": result["outcome"]}
        if result["outcome"] == "conflict":
            return JSONResponse({"error": "order_conflict", **meta}, status_code=409)
        if result["outcome"] == "committed_response_lost":
            return JSONResponse({"error": "lost_order_response", **meta}, status_code=503, headers={"Retry-After": "0"})
        return JSONResponse({**meta, "receipt": result["receipt"]}, status_code=result["http_status"])

    @app.get("/cases/{case_id}/orders")
    def case_orders(case_id: str) -> dict:
        return list_orders(store, case_id)

    @app.get("/inventory/sites/{site_id}/{lookup_path}")
    def lookup(
        site_id: str,
        lookup_path: str,
        x_case_id: str | None = Header(default=None),
        x_activity_id: str | None = Header(default=None),
        x_activity_attempt: str | None = Header(default=None),
    ):
        lookup_name = LOOKUP_PATHS.get(lookup_path)
        if lookup_name is None:
            return JSONResponse({"error": "unknown_lookup", "lookup": lookup_path}, status_code=404)
        if not x_case_id:
            return JSONResponse({"error": ERROR_MISSING_CASE_ID}, status_code=400)
        try:
            attempt = int(x_activity_attempt) if x_activity_attempt else None
        except ValueError:
            attempt = None
        result = store.record_lookup(
            case_id=x_case_id,
            site=site_id,
            lookup=lookup_name,
            activity_id=x_activity_id,
            activity_attempt=attempt,
            decide=_decide(site_id, lookup_name),
        )
        meta = {
            "case_id": x_case_id,
            "site": site_id,
            "lookup": lookup_name,
            "request_number": result["request_number"],
            "activity_id": x_activity_id,
            "activity_attempt": attempt,
            "observed_at": result["observed_at"],
        }
        if result["http_status"] != 200:
            return JSONResponse(
                {"error": result["outcome"], **meta},
                status_code=result["http_status"],
                headers={"Retry-After": "0"} if result["http_status"] == 503 else None,
            )
        site = find_site(site_id)
        body = {**meta, "site_name": site.name, "value": result["value_mbps"], "unit": UNIT}
        if lookup_name == LOOKUP_CURRENT_SERVICE_SPEED:
            body["service_id"] = site.service_id
        return body

    return app
