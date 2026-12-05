"""Presenter web app.

Drives the case Workflow by string names (CONTRACT.md) and imports nothing from
the worker package. It never holds OPENAI_API_KEY. The browser reads the cases
projection, so every page works while the Worker is down.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import httpx
from fastapi import Body, FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy

from app.cases import DecisionRefused, case_view, send_decision
from app.store import TERMINAL, CaseStore
from shared.config import Settings
from shared.modes import MODE_LABELS, read_mode, resolve_model
from shared.temporal import connect_app_client

# Names from CONTRACT.md
WORKFLOW_TYPE = "BranchUpgradeCase"

STATIC_DIR = Path(__file__).parent / "static"
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
DEFAULT_FAULTS = {"st_louis_current_speed": True, "tulsa_router_capacity": False, "lost_order_response": False}
TEST_OPTIONS_ENV = "APP_ENABLE_TEST_OPTIONS"
CRASH_COMMAND = "./scripts/worker-crash.sh"
RESTART_COMMAND = "./scripts/worker-start.sh"
RECONCILE_AFTER_SECONDS = 5
FEATURED_REQUEST = (
    "My customer wants 1 Gbps at their St. Louis and Tulsa branches. Which sites can we upgrade "
    "using their existing equipment? Prepare the eligible orders for my review."
)


def case_id_for(settings: Settings, submit_token: str) -> str:
    """Stable case ID (and Workflow ID) for a submit token, so retries find the same case."""
    return settings.workflow_id_prefix + hashlib.sha256(submit_token.encode()).hexdigest()[:12]


class TemporalLink:
    """Lazily connected Temporal Client; reconnects after a failure."""

    def __init__(self, settings: Settings, client: Client | None = None):
        self.settings = settings
        self.client = client
        self.error: str | None = None
        self._lock = asyncio.Lock()

    async def get(self) -> Client | None:
        if self.client is not None:
            return self.client
        async with self._lock:
            if self.client is None:
                try:
                    self.client = await asyncio.wait_for(connect_app_client(self.settings), timeout=5)
                    self.error = None
                except Exception as exc:  # noqa: BLE001
                    self.error = f"cannot reach Temporal at {self.settings.temporal_address} (Namespace {self.settings.temporal_namespace}): {exc}"
        return self.client


def _age_seconds(iso: str) -> float:
    try:
        then = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return 0
    return (datetime.now(UTC) - then).total_seconds()


def create_app(settings: Settings, store: CaseStore, client: Client | None = None) -> FastAPI:
    # The web app must never hold the OpenAI key, even if a caller exported it.
    os.environ.pop("OPENAI_API_KEY", None)
    temporal = TemporalLink(settings, client)
    test_options = os.environ.get(TEST_OPTIONS_ENV) == "1"

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await temporal.get()
        yield

    app = FastAPI(title="Branch upgrade agent", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.store = store
    app.state.settings = settings
    app.state.temporal = temporal
    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    def mode() -> str:
        return read_mode(settings.data_dir)

    def decorate(view: dict) -> dict:
        view["temporal_ui_url"] = settings.workflow_ui_url(view["case_id"], view.get("run_id"))
        view["mode_label"] = MODE_LABELS.get(view["mode"], view["mode"])
        view["case_url"] = f"/cases/{view['case_id']}"
        return view

    async def reconcile(case_id: str) -> None:
        """If the projection is behind a closed Workflow (a final publish was lost),
        read the result from history. No Worker or Query is needed for that."""
        case = store.get_case(case_id)
        if case is None or case["status"] in TERMINAL or not case["run_id"]:
            return
        if _age_seconds(case["updated_at"]) < RECONCILE_AFTER_SECONDS:
            return
        client = await temporal.get()
        if client is None:
            return
        try:
            handle = client.get_workflow_handle(case_id)
            desc = await asyncio.wait_for(handle.describe(), timeout=3)
            if desc.status == WorkflowExecutionStatus.RUNNING:
                return
            if desc.status == WorkflowExecutionStatus.COMPLETED:
                result = await asyncio.wait_for(handle.result(), timeout=5)
                store.apply_state(case_id, {**result, "seq": int(result.get("seq", 0)) + 1_000_000})
            else:
                state = dict(case["state"] or {})
                state.update(case_id=case_id, status="error", seq=max(case["seq"], 0) + 1_000_000,
                             reason=f"The case Workflow ended as {desc.status.name.lower() if desc.status else 'unknown'}.")
                store.apply_state(case_id, state)
        except Exception:  # noqa: BLE001
            return

    # -- pages ----------------------------------------------------------------

    @app.get("/")
    def index():
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/cases/{case_id}")
    def case_page(case_id: str):
        return FileResponse(STATIC_DIR / "index.html")

    # -- health and config ------------------------------------------------------

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "service": "web", "openai_key_in_env": "OPENAI_API_KEY" in os.environ}

    @app.get("/api/config")
    async def config() -> dict:
        m = mode()
        await temporal.get()
        return {
            "mode": m,
            "mode_label": MODE_LABELS[m],
            "model": resolve_model(m),
            "temporal_address": settings.temporal_address,
            "temporal_namespace": settings.temporal_namespace,
            "temporal_ui_base_url": settings.temporal_ui_base_url,
            "temporal_connected": temporal.client is not None,
            "temporal_error": temporal.error,
            "task_queue": settings.task_queue,
            "featured_request": FEATURED_REQUEST,
            "default_faults": DEFAULT_FAULTS,
            "crash_command": CRASH_COMMAND,
            "restart_command": RESTART_COMMAND,
        }

    @app.get("/api/worker-status")
    async def worker_status() -> dict:
        """From the Worker's own status endpoint, never from a Workflow Query."""
        try:
            async with httpx.AsyncClient(timeout=1.0, transport=httpx.AsyncHTTPTransport(retries=0)) as http:
                resp = await http.get(f"{settings.worker_status_url}/health")
            body = resp.json() if resp.status_code == 200 else {}
        except (httpx.HTTPError, ValueError):
            body = {}
        online = body.get("status") == "ok"
        return {
            "online": online,
            "mode": body.get("mode"),
            "task_queue": body.get("task_queue"),
            "pid": body.get("pid"),
            "configured_mode": mode(),
            "mode_mismatch": bool(online and body.get("mode") and body.get("mode") != mode()),
            "crash_command": CRASH_COMMAND,
            "restart_command": RESTART_COMMAND,
        }

    # -- cases ------------------------------------------------------------------

    @app.get("/api/cases")
    def list_cases(open_only: bool = False) -> dict:
        cases = store.list_cases(open_only=open_only)
        return {"cases": [{"case_id": c["case_id"], "status": c["status"], "mode": c["mode"], "created_at": c["created_at"]} for c in cases]}

    @app.post("/api/cases")
    async def start_case(body: dict = Body(...)):
        token = str(body.get("submit_token") or "")
        if not TOKEN_RE.match(token):
            return JSONResponse({"error": "submit_token must be 8 to 128 letters, digits, '-' or '_'"}, status_code=422)
        request_text = str(body.get("request_text") or "").strip()
        if not request_text:
            return JSONResponse({"error": "request_text is required"}, status_code=422)
        if len(request_text) > 2000:
            return JSONResponse({"error": "request_text is too long"}, status_code=422)
        raw_faults = body.get("faults") or {}
        faults = {k: bool(raw_faults.get(k, v)) for k, v in DEFAULT_FAULTS.items()}
        test_behaviors = None
        if test_options:
            if raw_faults.get("test_switches"):
                faults["test_switches"] = raw_faults["test_switches"]
            test_behaviors = body.get("test_behaviors") or None
        elif body.get("test_behaviors") or raw_faults.get("test_switches"):
            return JSONResponse({"error": f"test options need {TEST_OPTIONS_ENV}=1"}, status_code=422)

        m = mode()
        case_id = case_id_for(settings, token)
        case, _created = store.create_case(
            case_id=case_id, submit_token=token, request_text=request_text, mode=m, model=resolve_model(m), faults=faults
        )
        if not case["run_id"]:
            client = await temporal.get()
            if client is None:
                store.set_start_error(case_id, temporal.error or "Temporal unavailable")
                return JSONResponse({"error": temporal.error, "case": decorate(case_view(store, case_id))}, status_code=503)
            try:
                handle = await client.start_workflow(
                    WORKFLOW_TYPE,
                    {
                        "case_id": case_id,
                        "request_text": case["request_text"],
                        "mode": case["mode"],
                        "model": case["model"],
                        "faults": case["faults"],
                        "submit_token": token,
                        "test_behaviors": test_behaviors,
                    },
                    id=case_id,
                    task_queue=settings.task_queue,
                    id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
                    id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                )
            except Exception as exc:  # noqa: BLE001
                store.set_start_error(case_id, f"could not start the case Workflow: {exc}")
                return JSONResponse({"error": str(exc), "case": decorate(case_view(store, case_id))}, status_code=503)
            store.set_run_id(case_id, handle.result_run_id or handle.first_execution_run_id or "")
        return decorate(case_view(store, case_id))

    @app.get("/api/cases/{case_id}")
    async def get_case(case_id: str):
        await reconcile(case_id)
        view = case_view(store, case_id)
        if view is None:
            return JSONResponse({"error": "unknown_case"}, status_code=404)
        return decorate(view)

    @app.post("/api/cases/{case_id}/decision")
    async def decide(case_id: str, body: dict = Body(...)):
        client = await temporal.get()
        if client is None:
            return JSONResponse({"error": temporal.error}, status_code=503)
        try:
            receipt = await send_decision(client, store, case_id, str(body.get("proposal_id", "")), str(body.get("decision", "")))
        except DecisionRefused as exc:
            return JSONResponse({"error": str(exc)}, status_code=exc.status)
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": f"the decision was not sent: {exc}"}, status_code=503)
        return {"receipt": receipt, "case": decorate(case_view(store, case_id))}

    @app.get("/api/cases/{case_id}/attempts")
    async def attempts(case_id: str):
        """Passthrough of the telecom API's attempt logs. Works with the Worker down."""
        if store.get_case(case_id) is None:
            return JSONResponse({"error": "unknown_case"}, status_code=404)
        try:
            async with httpx.AsyncClient(base_url=settings.telecom_api_url, timeout=3.0, transport=httpx.AsyncHTTPTransport(retries=0)) as http:
                inv = await http.get(f"/cases/{case_id}/inventory-attempts")
                orders = await http.get(f"/cases/{case_id}/orders")
        except httpx.HTTPError as exc:
            return JSONResponse({"error": f"telecom API unreachable at {settings.telecom_api_url}: {exc}"}, status_code=502)
        return {"case_id": case_id, "inventory": inv.json().get("attempts", []), "orders": orders.json()}

    # -- Workflow publishes -------------------------------------------------------

    @app.post("/internal/cases/{case_id}/state")
    def publish_state(case_id: str, state: dict = Body(...)):
        if state.get("case_id") not in (None, case_id):
            return JSONResponse({"error": "case_id mismatch"}, status_code=422)
        if store.get_case(case_id) is None:
            return JSONResponse({"error": "unknown_case"}, status_code=404)
        applied = store.apply_state(case_id, state)
        return {"case_id": case_id, "applied": applied, "seq": state.get("seq")}

    return app
