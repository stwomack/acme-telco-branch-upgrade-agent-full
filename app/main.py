"""Presenter web app (FastAPI). This module grows the full case lifecycle in S08.

Endpoints here:
  POST /internal/cases/{case_id}/state   the Workflow's publish Activity posts state
  GET  /api/cases/{case_id}              the browser's view, no Query involved
  POST /api/cases/{case_id}/decision     approve or reject the current proposal
"""

from __future__ import annotations

from fastapi import Body, FastAPI
from fastapi.responses import JSONResponse
from temporalio.client import Client

from app.cases import DecisionRefused, case_view, send_decision
from app.store import CaseStore


def create_app(store: CaseStore, client: Client | None = None) -> FastAPI:
    app = FastAPI(title="Branch upgrade agent", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store = store
    app.state.client = client

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "service": "web"}

    @app.post("/internal/cases/{case_id}/state")
    def publish_state(case_id: str, state: dict = Body(...)):
        if state.get("case_id") not in (None, case_id):
            return JSONResponse({"error": "case_id mismatch"}, status_code=422)
        if store.get_case(case_id) is None:
            return JSONResponse({"error": "unknown_case"}, status_code=404)
        applied = store.apply_state(case_id, state)
        return {"case_id": case_id, "applied": applied, "seq": state.get("seq")}

    @app.get("/api/cases/{case_id}")
    def get_case(case_id: str):
        view = case_view(store, case_id)
        if view is None:
            return JSONResponse({"error": "unknown_case"}, status_code=404)
        return view

    @app.post("/api/cases/{case_id}/decision")
    async def decide(case_id: str, body: dict = Body(...)):
        if app.state.client is None:
            return JSONResponse({"error": "temporal_unavailable"}, status_code=503)
        try:
            receipt = await send_decision(app.state.client, store, case_id, str(body.get("proposal_id", "")), str(body.get("decision", "")))
        except DecisionRefused as exc:
            return JSONResponse({"error": str(exc)}, status_code=exc.status)
        return {"receipt": receipt, "case": case_view(store, case_id)}

    return app
