"""Process control for the three app processes. Called by the scripts in this folder.

Each process gets a log and a PID file under <DATA_DIR>/run holding its PID,
start time and command line. A PID is signaled only when all three still match
(so a recycled PID is never touched). No command here ever starts, stops or
reconfigures Temporal.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from shared.config import ConfigError, Settings, load_settings  # noqa: E402
from shared.modes import MODE_LABELS, MODE_LIVE, MODE_REHEARSAL, ModeError, mode_path, read_mode, resolve_model, write_mode  # noqa: E402

PYTHON = sys.executable
START_TIMEOUT = float(os.environ.get("START_TIMEOUT", "25"))
STOP_TIMEOUT = float(os.environ.get("STOP_TIMEOUT", "20"))
TEMPORAL_TIMEOUT = float(os.environ.get("TEMPORAL_CHECK_TIMEOUT", "5"))
OPENAI_CHECK_TIMEOUT = float(os.environ.get("OPENAI_CHECK_TIMEOUT", "10"))
KEY = "OPENAI_API_KEY"


class CtlError(Exception):
    pass


def say(msg: str) -> None:
    print(msg, flush=True)


# ---------------------------------------------------------------------------
# Environment


def load_dotenv() -> dict[str, str]:
    """Values from ROOT/.env, without overriding the caller's environment."""
    path = ROOT / ".env"
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        values[k.strip()] = v.strip().strip('"').strip("'")
    return values


def base_env() -> dict[str, str]:
    env = dict(os.environ)
    for k, v in load_dotenv().items():
        if k not in env and v:
            env[k] = v
    if env.get(KEY, "").startswith("your-"):
        env.pop(KEY)  # the .env.example placeholder is not a key
    return env


def settings_from(env: dict[str, str]) -> Settings:
    try:
        return load_settings(env)
    except ConfigError as exc:
        raise CtlError(str(exc)) from exc


# ---------------------------------------------------------------------------
# Components


@dataclass(frozen=True)
class Component:
    name: str
    label: str
    module: str
    port_attr: str
    gets_key: bool = False

    def port(self, s: Settings) -> int:
        return getattr(s, self.port_attr)

    def health_url(self, s: Settings) -> str:
        return f"http://{s.bind_host}:{self.port(s)}/health"


TELECOM = Component("telecom-api", "telecom API", "services.telecom", "telecom_api_port")
WORKER = Component("worker", "agent Worker", "worker", "worker_status_port", gets_key=True)
WEB = Component("web", "web app", "app", "web_port")
ALL = (TELECOM, WORKER, WEB)
BY_NAME = {c.name: c for c in ALL}


def run_dir(s: Settings) -> Path:
    return s.data_dir / "run"


def log_dir(s: Settings) -> Path:
    return s.data_dir / "logs"


def pid_file(s: Settings, c: Component) -> Path:
    return run_dir(s) / f"{c.name}.json"


def log_file(s: Settings, c: Component) -> Path:
    return log_dir(s) / f"{c.name}.log"


def ps_field(pid: int, field: str) -> str | None:
    try:
        out = subprocess.run(["ps", "-o", f"{field}=", "-p", str(pid)], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    value = out.stdout.strip()
    return value or None


def identity(pid: int) -> dict | None:
    start = ps_field(pid, "lstart")
    cmd = ps_field(pid, "command")
    if start is None or cmd is None:
        return None
    return {"pid": pid, "start_time": start, "command": cmd}


def read_record(s: Settings, c: Component) -> dict | None:
    path = pid_file(s, c)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {"pid": -1}


def verified_pid(s: Settings, c: Component) -> int | None:
    """The recorded PID if that exact process is still alive, else None (and a stale record is removed)."""
    rec = read_record(s, c)
    if rec is None:
        return None
    pid = int(rec.get("pid", -1))
    current = identity(pid) if pid > 0 else None
    if current and current["start_time"] == rec.get("start_time") and current["command"] == rec.get("command"):
        return pid
    pid_file(s, c).unlink(missing_ok=True)
    say(f"{c.label}: removed stale PID file (PID {pid} is {'gone' if current is None else 'a different process'})")
    return None


def port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) == 0


def http_ok(url: str, timeout: float = 1.0) -> dict | None:
    import httpx

    try:
        r = httpx.get(url, timeout=timeout)
        return r.json() if r.status_code == 200 else None
    except Exception:  # noqa: BLE001
        return None


def child_env(env: dict[str, str], c: Component) -> dict[str, str]:
    out = dict(env)
    if not c.gets_key:
        out.pop(KEY, None)  # the key reaches only the Worker
    out["PYTHONUNBUFFERED"] = "1"
    return out


def tail(path: Path, n: int = 15) -> str:
    try:
        return "\n".join(path.read_text(errors="replace").splitlines()[-n:])
    except OSError:
        return ""


def start_component(s: Settings, env: dict[str, str], c: Component) -> bool:
    """Start one component. Returns True if this call started it, False if it was already running."""
    pid = verified_pid(s, c)
    if pid is not None:
        if http_ok(c.health_url(s)):
            say(f"{c.label}: already running (PID {pid})")
            return False
        raise CtlError(f"{c.label}: PID {pid} is running but not answering {c.health_url(s)}; check {log_file(s, c)}")
    port = c.port(s)
    if port_in_use(s.bind_host, port):
        raise CtlError(f"{c.label}: port {port} on {s.bind_host} is already in use by another process; free it or set the port variable")
    run_dir(s).mkdir(parents=True, exist_ok=True)
    log_dir(s).mkdir(parents=True, exist_ok=True)
    log = open(log_file(s, c), "a")
    log.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} starting {c.label} on {s.bind_host}:{port}\n")
    log.flush()
    proc = subprocess.Popen(
        [PYTHON, "-m", c.module], cwd=ROOT, env=child_env(env, c), stdout=log, stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL, start_new_session=True,
    )
    log.close()
    ident = None
    for _ in range(50):
        ident = identity(proc.pid)
        if ident:
            break
        time.sleep(0.02)
    if ident is None:
        raise CtlError(f"{c.label}: exited immediately; see {log_file(s, c)}\n{tail(log_file(s, c))}")
    pid_file(s, c).write_text(json.dumps({**ident, "component": c.name, "port": port}))
    deadline = time.monotonic() + START_TIMEOUT
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            pid_file(s, c).unlink(missing_ok=True)
            raise CtlError(f"{c.label}: exited with code {proc.returncode} during startup; see {log_file(s, c)}\n{tail(log_file(s, c))}")
        if http_ok(c.health_url(s)):
            say(f"{c.label}: started (PID {proc.pid}), log {log_file(s, c)}")
            return True
        time.sleep(0.2)
    terminate(proc.pid, c, s)
    pid_file(s, c).unlink(missing_ok=True)
    raise CtlError(f"{c.label}: not ready after {START_TIMEOUT:.0f} s at {c.health_url(s)}; see {log_file(s, c)}\n{tail(log_file(s, c))}")


def wait_gone(pid: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if identity(pid) is None:
            return True
        try:
            if os.waitpid(pid, os.WNOHANG)[0] == pid:
                return True
        except ChildProcessError:
            pass
        time.sleep(0.1)
    return identity(pid) is None


def terminate(pid: int, c: Component, s: Settings) -> None:
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    if not wait_gone(pid, STOP_TIMEOUT):
        say(f"{c.label}: PID {pid} did not exit within {STOP_TIMEOUT:.0f} s after SIGTERM; sending SIGKILL")
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        wait_gone(pid, 5)


def stop_component(s: Settings, c: Component) -> bool:
    pid = verified_pid(s, c)
    if pid is None:
        say(f"{c.label}: not running")
        return False
    terminate(pid, c, s)
    pid_file(s, c).unlink(missing_ok=True)
    say(f"{c.label}: stopped (PID {pid})")
    return True


# ---------------------------------------------------------------------------
# Temporal and mode


def check_temporal(s: Settings) -> str:
    """Connect and describe the Namespace. Returns the server version or raises CtlError."""
    from temporalio.api.workflowservice.v1 import DescribeNamespaceRequest, GetSystemInfoRequest
    from temporalio.client import Client

    async def probe() -> str:
        client = await Client.connect(s.temporal_address, namespace=s.temporal_namespace)
        await client.workflow_service.describe_namespace(DescribeNamespaceRequest(namespace=s.temporal_namespace))
        info = await client.workflow_service.get_system_info(GetSystemInfoRequest())
        return info.server_version or "unknown"

    try:
        return asyncio.run(asyncio.wait_for(probe(), TEMPORAL_TIMEOUT))
    except Exception as exc:  # noqa: BLE001
        detail = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
        raise CtlError(
            f"Temporal is not reachable at {s.temporal_address} (Namespace {s.temporal_namespace}): {detail}. "
            "Start your Temporal Service (for example: temporal server start-dev --db-filename temporal.db) "
            "or set TEMPORAL_ADDRESS and TEMPORAL_NAMESPACE. These scripts never start Temporal."
        ) from exc


def running_worker_mode(s: Settings) -> str | None:
    if verified_pid(s, WORKER) is None:
        return None
    body = http_ok(WORKER.health_url(s))
    return body.get("mode") if body else None


def require_live_config(env: dict[str, str]) -> None:
    if not env.get(KEY):
        raise CtlError(
            f"Live OpenAI mode needs {KEY}. Put it in .env (see .env.example) or export it, "
            "or start offline with ./scripts/start.sh --rehearsal."
        )
    model = resolve_model(MODE_LIVE, env)
    if not model:
        raise CtlError("Live OpenAI mode needs a model; set OPENAI_MODEL.")
    check_openai_model(env, model)


def check_openai_model(env: dict[str, str], model: str) -> None:
    """Ask OpenAI whether this key can use the model. The key is sent, never printed."""
    import httpx

    base = (env.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
    try:
        with httpx.Client(timeout=OPENAI_CHECK_TIMEOUT, transport=httpx.HTTPTransport(retries=0)) as http:
            r = http.get(f"{base}/models/{model}", headers={"Authorization": f"Bearer {env[KEY]}"})
    except httpx.HTTPError as exc:
        raise CtlError(f"Live OpenAI mode: cannot reach OpenAI at {base} to check model {model}: {type(exc).__name__}. "
                       "Check the network, or start offline with ./scripts/start.sh --rehearsal.") from exc
    if r.status_code == 200:
        say(f"OpenAI: model {model} is available to this key")
        return
    if r.status_code in (401, 403):
        raise CtlError(f"Live OpenAI mode: OpenAI rejected {KEY} (HTTP {r.status_code}). Check the key in .env or the environment.")
    if r.status_code == 404:
        raise CtlError(f"Live OpenAI mode: model {model} is not available to this key (HTTP 404). "
                       "Set OPENAI_MODEL to a model your account can use, or unset it for the default.")
    raise CtlError(f"Live OpenAI mode: OpenAI returned HTTP {r.status_code} when checking model {model}. Try again, "
                   "or start offline with ./scripts/start.sh --rehearsal.")


# ---------------------------------------------------------------------------
# Commands


def cmd_start(s: Settings, env: dict[str, str], mode: str) -> int:
    current = running_worker_mode(s)
    if current is not None and current != mode:
        raise CtlError(
            f"mode mismatch: the running Worker uses {MODE_LABELS[current]} ({current}) but {MODE_LABELS[mode]} ({mode}) was requested. "
            f"Run ./scripts/stop.sh first, or start with --{current}."
        )
    version = check_temporal(s)
    say(f"Temporal: reachable at {s.temporal_address}, Namespace {s.temporal_namespace} (server {version})")
    if mode == MODE_LIVE:
        require_live_config(env)
    s.data_dir.mkdir(parents=True, exist_ok=True)
    write_mode(s.data_dir, mode)
    say(f"mode: {MODE_LABELS[mode]}, model {resolve_model(mode, env)}, task queue {s.task_queue}, data {s.data_dir}")
    say("fixtures: built into the telecom API (St. Louis, Tulsa); its database is created on first start")
    started: list[Component] = []
    try:
        for c in ALL:
            if start_component(s, env, c):
                started.append(c)
    except CtlError:
        for c in reversed(started):
            say(f"cleaning up: stopping the {c.label} this start launched")
            stop_component(s, c)
        raise
    say("")
    say(f"App:              {s.web_url}")
    say(f"Temporal Web UI:  {s.temporal_ui_base_url.rstrip('/')}/namespaces/{s.temporal_namespace}/workflows")
    return 0


def cmd_component_start(s: Settings, env: dict[str, str], c: Component) -> int:
    if c is WORKER:
        mode = read_mode(s.data_dir, env)
        if not mode_path(s.data_dir).exists():
            write_mode(s.data_dir, mode)
        if mode == MODE_LIVE:
            require_live_config(env)
        check_temporal(s)
        say(f"Worker mode: {MODE_LABELS[mode]}, task queue {s.task_queue} (from {mode_path(s.data_dir)})")
    if c is WEB:
        check_temporal(s)
    start_component(s, env, c)
    if c is WEB:
        say(f"App: {s.web_url}")
    return 0


def cmd_stop(s: Settings) -> int:
    for c in reversed(ALL):
        stop_component(s, c)
    return 0


def cmd_worker_crash(s: Settings) -> int:
    pid = verified_pid(s, WORKER)
    if pid is None:
        raise CtlError("agent Worker: no verified running Worker to crash. Start it with ./scripts/worker-start.sh")
    rec = read_record(s, WORKER)
    say(f"agent Worker: verified PID {pid} ({rec['command']}, started {rec['start_time']})")
    os.kill(pid, signal.SIGKILL)
    say(f"agent Worker: sent SIGKILL to PID {pid}")
    if not wait_gone(pid, 5):
        raise CtlError(f"agent Worker: PID {pid} is still present after SIGKILL")
    pid_file(s, WORKER).unlink(missing_ok=True)
    say("agent Worker: down. The web app, telecom API and Temporal are still running.")
    say("Restart it with: ./scripts/worker-start.sh")
    return 0


def cmd_status(s: Settings, env: dict[str, str]) -> int:
    try:
        mode = read_mode(s.data_dir, env)
        mode_text = f"{MODE_LABELS[mode]} ({mode}), model {resolve_model(mode, env)}"
    except ModeError as exc:
        mode_text = f"unreadable: {exc}"
    say(f"Mode:             {mode_text}")
    say(f"Task queue:       {s.task_queue}")
    say(f"Data directory:   {s.data_dir}")
    for c in ALL:
        pid = verified_pid(s, c)
        healthy = http_ok(c.health_url(s)) if pid else None
        state = f"running (PID {pid})" if pid and healthy else f"not answering (PID {pid})" if pid else "stopped"
        say(f"{c.label + ':':18}{state}")
    worker = http_ok(WORKER.health_url(s))
    say(f"Worker available: {'yes, ' + str(worker.get('mode')) if worker else 'no (restart with ./scripts/worker-start.sh)'}")
    try:
        version = check_temporal(s)
        say(f"Temporal:         reachable at {s.temporal_address}, Namespace {s.temporal_namespace} (server {version})")
    except CtlError as exc:
        say(f"Temporal:         {exc}")
    say(f"App URL:          {s.web_url}")
    say(f"Temporal Web UI:  {s.temporal_ui_base_url.rstrip('/')}/namespaces/{s.temporal_namespace}/workflows")
    cases = http_ok(f"{s.web_url}/api/cases?open_only=true", timeout=2)
    if cases is None:
        say("Active cases:     unavailable (web app is not running)")
    else:
        ids = [c["case_id"] + f" ({c['status']})" for c in cases.get("cases", [])]
        say(f"Active cases:     {', '.join(ids) if ids else 'none'}")
    return 0


# ---------------------------------------------------------------------------
# Reset

WEB_DB = "web.sqlite3"
TELECOM_DB = "telecom.sqlite3"
TERMINAL_STATUSES = ("needs_clarification", "completed", "rejected", "blocked", "error")


def db_files(s: Settings) -> list[Path]:
    return [s.data_dir / f"{name}{suffix}" for name in (WEB_DB, TELECOM_DB) for suffix in ("", "-wal", "-shm")]


def explain_reset(s: Settings) -> int:
    say("reset.sh clears and reseeds this demo's business data, then exits. It changes nothing without --yes.")
    say("")
    say(f"Data directory:   {s.data_dir}")
    say(f"  {WEB_DB}       the web app's cases and Signal receipts: emptied")
    say(f"  {TELECOM_DB}   the telecom API's lookup counters, attempt logs, orders and order attempts: emptied")
    say("  The fictional St. Louis and Tulsa fixtures are built into the telecom API and come back unchanged.")
    say("  Logs, the saved mode and Temporal history are kept. Other data directories are not touched.")
    say("")
    say("It refuses while any app process is running, while this demo has open cases, or when it cannot check either.")
    say("Run: ./scripts/stop.sh, then ./scripts/reset.sh --yes")
    return 0


def local_open_cases(s: Settings) -> list[str]:
    """Cases the web app's projection does not show as finished. Raises CtlError if unreadable."""
    import sqlite3

    path = s.data_dir / WEB_DB
    if not path.exists():
        return []
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            marks = ",".join("?" for _ in TERMINAL_STATUSES)
            rows = conn.execute(f"SELECT case_id FROM cases WHERE status NOT IN ({marks})", TERMINAL_STATUSES).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise CtlError(f"reset refused: cannot read the case list in {path}: {exc}. Nothing was changed.") from exc
    return [r[0] for r in rows]


def temporal_open_cases(s: Settings, candidates: list[str]) -> list[str]:
    """Running executions for this demo: by task queue and Workflow ID prefix, plus the local candidates."""
    from temporalio.client import Client
    from temporalio.service import RPCError, RPCStatusCode

    async def probe() -> list[str]:
        client = await Client.connect(s.temporal_address, namespace=s.temporal_namespace)
        query = (f'WorkflowId STARTS_WITH "{s.workflow_id_prefix}" AND TaskQueue = "{s.task_queue}" '
                 'AND ExecutionStatus = "Running"')
        running = {w.id async for w in client.list_workflows(query)}
        for case_id in candidates:
            try:
                desc = await client.get_workflow_handle(case_id).describe()
            except RPCError as exc:
                if exc.status == RPCStatusCode.NOT_FOUND:
                    continue  # the start never reached Temporal
                raise
            if desc.status is not None and desc.status.name == "RUNNING":
                running.add(case_id)
        return sorted(running)

    try:
        return asyncio.run(asyncio.wait_for(probe(), TEMPORAL_TIMEOUT * 2))
    except Exception as exc:  # noqa: BLE001
        detail = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
        raise CtlError(
            f"reset refused: cannot check for open demo cases in Temporal at {s.temporal_address} "
            f"(Namespace {s.temporal_namespace}): {detail}. Nothing was changed."
        ) from exc


def cmd_reset(s: Settings, yes: bool) -> int:
    if not yes:
        return explain_reset(s)
    running = []
    for c in ALL:
        pid = verified_pid(s, c)
        if pid is not None:
            running.append(f"{c.label} (PID {pid})")
        elif port_in_use(s.bind_host, c.port(s)):
            running.append(f"{c.label} (port {c.port(s)} is in use)")
    if running:
        raise CtlError(f"reset refused: the app is running: {', '.join(running)}. Run ./scripts/stop.sh first. Nothing was changed.")
    open_cases = temporal_open_cases(s, local_open_cases(s))
    if open_cases:
        raise CtlError(
            f"reset refused: open demo cases exist: {', '.join(open_cases)}. Finish them (approve or reject) "
            "or let them complete, then reset. Nothing was changed."
        )
    removed = [p for p in db_files(s) if p.exists()]
    for p in removed:
        p.unlink()
    from app.store import CaseStore
    from services.telecom.store import TelecomStore

    s.data_dir.mkdir(parents=True, exist_ok=True)
    CaseStore(s.data_dir / WEB_DB)
    TelecomStore(s.data_dir / TELECOM_DB)
    say(f"reset: removed {len(removed)} database file(s) under {s.data_dir}")
    say(f"reset: created empty {WEB_DB} and {TELECOM_DB}. Fixtures are built into the telecom API.")
    say("reset: Temporal history was not touched.")
    return 0


def main(argv: list[str]) -> int:
    # Behave like a normal CLI when piped into head or similar: exit quietly on a closed pipe.
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    parser = argparse.ArgumentParser(prog="ctl")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_start = sub.add_parser("start")
    group = p_start.add_mutually_exclusive_group()
    group.add_argument("--live", action="store_true")
    group.add_argument("--rehearsal", action="store_true")
    for name in ("stop", "status", "worker-crash", "check-temporal"):
        sub.add_parser(name)
    sub.add_parser("reset").add_argument("--yes", action="store_true")
    for c in ALL:
        sub.add_parser(f"{c.name}-start")
        sub.add_parser(f"{c.name}-stop")
    args = parser.parse_args(argv)
    env = base_env()
    try:
        s = settings_from(env)
        if args.cmd == "start":
            return cmd_start(s, env, MODE_REHEARSAL if args.rehearsal else MODE_LIVE)
        if args.cmd == "stop":
            return cmd_stop(s)
        if args.cmd == "status":
            return cmd_status(s, env)
        if args.cmd == "reset":
            return cmd_reset(s, args.yes)
        if args.cmd == "worker-crash":
            return cmd_worker_crash(s)
        if args.cmd == "check-temporal":
            say(f"Temporal: reachable (server {check_temporal(s)})")
            return 0
        name, action = args.cmd.rsplit("-", 1)
        c = BY_NAME[name]
        return cmd_component_start(s, env, c) if action == "start" else (stop_component(s, c) and 0) or 0
    except (CtlError, ModeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
