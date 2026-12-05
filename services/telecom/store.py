"""SQLite storage owned by the telecom API process.

Each write that pairs a counter with an attempt row runs in one IMMEDIATE
transaction so the counter and the log never disagree.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from shared.constants import DEFAULT_LOOKUP_FAULTS, LOOKUP_FAULTS

SCHEMA = """
CREATE TABLE IF NOT EXISTS case_faults (
    case_id TEXT PRIMARY KEY,
    config_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS inventory_counters (
    case_id TEXT NOT NULL,
    site TEXT NOT NULL,
    lookup TEXT NOT NULL,
    requests INTEGER NOT NULL,
    PRIMARY KEY (case_id, site, lookup)
);
CREATE TABLE IF NOT EXISTS inventory_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id TEXT NOT NULL,
    site TEXT NOT NULL,
    lookup TEXT NOT NULL,
    request_number INTEGER NOT NULL,
    activity_id TEXT,
    activity_attempt INTEGER,
    http_status INTEGER NOT NULL,
    outcome TEXT NOT NULL,
    value_mbps INTEGER,
    observed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS inventory_attempts_case ON inventory_attempts (case_id, id);
CREATE TABLE IF NOT EXISTS orders (
    receipt_id TEXT PRIMARY KEY,
    order_key TEXT NOT NULL UNIQUE,
    case_id TEXT NOT NULL,
    site TEXT NOT NULL,
    proposal_id TEXT NOT NULL,
    contents_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (case_id, site, proposal_id)
);
CREATE TABLE IF NOT EXISTS order_fault_state (
    case_id TEXT NOT NULL,
    site TEXT NOT NULL,
    lost_response_fired_at TEXT NOT NULL,
    PRIMARY KEY (case_id, site)
);
CREATE TABLE IF NOT EXISTS order_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id TEXT NOT NULL,
    site TEXT NOT NULL,
    order_key TEXT NOT NULL,
    attempt_number INTEGER NOT NULL,
    activity_id TEXT,
    activity_attempt INTEGER,
    http_status INTEGER NOT NULL,
    outcome TEXT NOT NULL,
    receipt_id TEXT,
    observed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS order_attempts_case ON order_attempts (case_id, id);
"""


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def normalize_faults(raw: dict | None) -> dict:
    """Fill a fault config with defaults. Unknown keys are dropped."""
    raw = raw or {}
    faults = {name: bool(raw.get(name, default)) for name, default in DEFAULT_LOOKUP_FAULTS.items()}
    faults["lost_order_response"] = bool(raw.get("lost_order_response", False))
    test = raw.get("test_switches") or {}
    faults["test_switches"] = {
        "unavailable_current_speed": sorted(set(test.get("unavailable_current_speed") or [])),
        "missing_capacity": sorted(set(test.get("missing_capacity") or [])),
        "always_unavailable": sorted(set(test.get("always_unavailable") or [])),
    }
    return faults


class TelecomStore:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
        finally:
            conn.close()

    # Fault configuration -------------------------------------------------

    def set_faults(self, case_id: str, raw: dict | None) -> dict:
        faults = normalize_faults(raw)
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO case_faults (case_id, config_json, created_at) VALUES (?, ?, ?) "
                "ON CONFLICT(case_id) DO UPDATE SET config_json = excluded.config_json",
                (case_id, json.dumps(faults, sort_keys=True), utc_now()),
            )
        return faults

    def get_faults(self, case_id: str, conn: sqlite3.Connection | None = None) -> dict:
        own = conn is None
        conn = conn or self._connect()
        try:
            row = conn.execute("SELECT config_json FROM case_faults WHERE case_id = ?", (case_id,)).fetchone()
        finally:
            if own:
                conn.close()
        return json.loads(row["config_json"]) if row else normalize_faults(None)

    # Inventory requests --------------------------------------------------

    def record_lookup(
        self,
        *,
        case_id: str,
        site: str,
        lookup: str,
        activity_id: str | None,
        activity_attempt: int | None,
        decide,
    ) -> dict:
        """Count one request and log its outcome atomically.

        decide(faults, request_number) returns (http_status, outcome, value_mbps).
        """
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO inventory_counters (case_id, site, lookup, requests) VALUES (?, ?, ?, 1) "
                "ON CONFLICT(case_id, site, lookup) DO UPDATE SET requests = requests + 1",
                (case_id, site, lookup),
            )
            request_number = conn.execute(
                "SELECT requests FROM inventory_counters WHERE case_id = ? AND site = ? AND lookup = ?",
                (case_id, site, lookup),
            ).fetchone()["requests"]
            faults = self.get_faults(case_id, conn)
            status, outcome, value = decide(faults, request_number)
            observed_at = utc_now()
            conn.execute(
                "INSERT INTO inventory_attempts (case_id, site, lookup, request_number, activity_id, "
                "activity_attempt, http_status, outcome, value_mbps, observed_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (case_id, site, lookup, request_number, activity_id, activity_attempt, status, outcome, value, observed_at),
            )
        return {
            "request_number": request_number,
            "http_status": status,
            "outcome": outcome,
            "value_mbps": value,
            "observed_at": observed_at,
        }

    def list_attempts(self, case_id: str) -> list[dict]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM inventory_attempts WHERE case_id = ? ORDER BY id", (case_id,)
            ).fetchall()
        finally:
            conn.close()
        return [
            {
                "case_id": r["case_id"],
                "site": r["site"],
                "lookup": r["lookup"],
                "request_number": r["request_number"],
                "activity_id": r["activity_id"],
                "activity_attempt": r["activity_attempt"],
                "http_status": r["http_status"],
                "outcome": r["outcome"],
                "value_mbps": r["value_mbps"],
                "observed_at": r["observed_at"],
            }
            for r in rows
        ]


ORDER_FIELDS = ("service_id", "old_mbps", "new_mbps")


def order_key(case_id: str, site: str, proposal_id: str) -> str:
    return f"{case_id}:{site}:{proposal_id}"


def _receipt(row: sqlite3.Row) -> dict:
    contents = json.loads(row["contents_json"])
    return {
        "receipt_id": row["receipt_id"],
        "order_key": row["order_key"],
        "case_id": row["case_id"],
        "site": row["site"],
        "proposal_id": row["proposal_id"],
        **contents,
        "status": "submitted",
        "created_at": row["created_at"],
    }


def submit_order(
    store: "TelecomStore",
    *,
    case_id: str,
    site: str,
    proposal_id: str,
    contents: dict,
    activity_id: str | None,
    activity_attempt: int | None,
) -> dict:
    """Create or replay one order in a single transaction.

    Returns {"http_status", "outcome", "receipt"}. Outcomes: created, replayed,
    committed_response_lost (order committed, retryable error returned once) and conflict.
    """
    key = order_key(case_id, site, proposal_id)
    contents = {k: contents[k] for k in ORDER_FIELDS}
    with store.transaction() as conn:
        attempt_number = 1 + conn.execute(
            "SELECT COUNT(*) AS n FROM order_attempts WHERE order_key = ?", (key,)
        ).fetchone()["n"]
        existing = conn.execute("SELECT * FROM orders WHERE order_key = ?", (key,)).fetchone()
        if existing is not None:
            if json.loads(existing["contents_json"]) == contents:
                status, outcome, receipt = 200, "replayed", _receipt(existing)
            else:
                status, outcome, receipt = 409, "conflict", None
        else:
            receipt_id = f"ORD-{secrets.token_hex(4).upper()}"
            now = utc_now()
            conn.execute(
                "INSERT INTO orders (receipt_id, order_key, case_id, site, proposal_id, contents_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (receipt_id, key, case_id, site, proposal_id, json.dumps(contents, sort_keys=True), now),
            )
            receipt = _receipt(conn.execute("SELECT * FROM orders WHERE order_key = ?", (key,)).fetchone())
            status, outcome = 201, "created"
            faults = store.get_faults(case_id, conn)
            if faults.get("lost_order_response"):
                fired = conn.execute(
                    "SELECT 1 FROM order_fault_state WHERE case_id = ? AND site = ?", (case_id, site)
                ).fetchone()
                if fired is None:
                    conn.execute(
                        "INSERT INTO order_fault_state (case_id, site, lost_response_fired_at) VALUES (?, ?, ?)",
                        (case_id, site, now),
                    )
                    status, outcome = 503, "committed_response_lost"
        conn.execute(
            "INSERT INTO order_attempts (case_id, site, order_key, attempt_number, activity_id, activity_attempt, "
            "http_status, outcome, receipt_id, observed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                case_id, site, key, attempt_number, activity_id, activity_attempt,
                status, outcome, receipt["receipt_id"] if receipt else None, utc_now(),
            ),
        )
    return {"http_status": status, "outcome": outcome, "receipt": receipt, "order_key": key, "attempt_number": attempt_number}


def list_orders(store: "TelecomStore", case_id: str) -> dict:
    conn = store._connect()
    try:
        orders = [_receipt(r) for r in conn.execute("SELECT * FROM orders WHERE case_id = ? ORDER BY created_at, receipt_id", (case_id,))]
        attempts = [dict(r) for r in conn.execute("SELECT * FROM order_attempts WHERE case_id = ? ORDER BY id", (case_id,))]
    finally:
        conn.close()
    counts: dict[str, int] = {}
    for o in orders:
        counts[o["site"]] = counts.get(o["site"], 0) + 1
    for a in attempts:
        a.pop("id", None)
    return {"case_id": case_id, "orders": orders, "order_counts": counts, "attempts": attempts}


def fault_applies(faults: dict, site: str, lookup: str) -> bool:
    return any(faults.get(name) and target == (site, lookup) for name, target in LOOKUP_FAULTS.items())
