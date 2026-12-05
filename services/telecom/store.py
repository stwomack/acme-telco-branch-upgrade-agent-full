"""SQLite storage owned by the telecom API process.

Each write that pairs a counter with an attempt row runs in one IMMEDIATE
transaction so the counter and the log never disagree.
"""

from __future__ import annotations

import json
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


def fault_applies(faults: dict, site: str, lookup: str) -> bool:
    return any(faults.get(name) and target == (site, lookup) for name, target in LOOKUP_FAULTS.items())
