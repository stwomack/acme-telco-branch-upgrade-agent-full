"""SQLite storage owned by the web app: the cases projection and Signal receipts.

The projection holds the last state the Workflow published. It is what the
browser reads, so the page works with the Worker down and never needs a Query.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
    case_id TEXT PRIMARY KEY,
    submit_token TEXT NOT NULL UNIQUE,
    request_text TEXT NOT NULL,
    mode TEXT NOT NULL,
    model TEXT NOT NULL,
    faults_json TEXT NOT NULL,
    run_id TEXT,
    seq INTEGER NOT NULL DEFAULT -1,
    status TEXT NOT NULL,
    state_json TEXT,
    start_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS signal_receipts (
    decision_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    proposal_id TEXT NOT NULL,
    decision TEXT NOT NULL,
    status TEXT NOT NULL,          -- sending | sent
    requested_at TEXT NOT NULL,
    sent_at TEXT,
    send_count INTEGER NOT NULL DEFAULT 0,
    UNIQUE (case_id, proposal_id)
);
"""

TERMINAL = {"needs_clarification", "completed", "rejected", "blocked", "error"}


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class CaseStore:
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

    # -- cases ----------------------------------------------------------------

    def create_case(self, *, case_id: str, submit_token: str, request_text: str, mode: str, model: str, faults: dict) -> tuple[dict, bool]:
        """Insert a case for a submit token. Returns (case, created). A repeated token returns the existing case."""
        now = utc_now()
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM cases WHERE submit_token = ?", (submit_token,)).fetchone()
            if row is not None:
                return self._row(row), False
            conn.execute(
                "INSERT INTO cases (case_id, submit_token, request_text, mode, model, faults_json, status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'starting', ?, ?)",
                (case_id, submit_token, request_text, mode, model, json.dumps(faults, sort_keys=True), now, now),
            )
            row = conn.execute("SELECT * FROM cases WHERE case_id = ?", (case_id,)).fetchone()
        return self._row(row), True

    def set_run_id(self, case_id: str, run_id: str) -> None:
        with self.transaction() as conn:
            conn.execute("UPDATE cases SET run_id = ?, start_error = NULL, updated_at = ? WHERE case_id = ?", (run_id, utc_now(), case_id))

    def set_start_error(self, case_id: str, error: str) -> None:
        with self.transaction() as conn:
            conn.execute("UPDATE cases SET start_error = ?, updated_at = ? WHERE case_id = ?", (error, utc_now(), case_id))

    def apply_state(self, case_id: str, state: dict) -> bool:
        """Store a published state if it is newer than the stored one. Stale states are ignored."""
        seq = int(state.get("seq", -1))
        with self.transaction() as conn:
            row = conn.execute("SELECT seq FROM cases WHERE case_id = ?", (case_id,)).fetchone()
            if row is None or seq <= row["seq"]:
                return False
            conn.execute(
                "UPDATE cases SET seq = ?, status = ?, state_json = ?, updated_at = ? WHERE case_id = ?",
                (seq, state.get("status", "unknown"), json.dumps(state, sort_keys=True), utc_now(), case_id),
            )
        return True

    def get_case(self, case_id: str) -> dict | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM cases WHERE case_id = ?", (case_id,)).fetchone()
        finally:
            conn.close()
        return self._row(row) if row else None

    def list_cases(self, *, open_only: bool = False) -> list[dict]:
        conn = self._connect()
        try:
            rows = conn.execute("SELECT * FROM cases ORDER BY created_at DESC").fetchall()
        finally:
            conn.close()
        cases = [self._row(r) for r in rows]
        return [c for c in cases if c["status"] not in TERMINAL] if open_only else cases

    @staticmethod
    def _row(row: sqlite3.Row) -> dict:
        return {
            "case_id": row["case_id"],
            "submit_token": row["submit_token"],
            "request_text": row["request_text"],
            "mode": row["mode"],
            "model": row["model"],
            "faults": json.loads(row["faults_json"]),
            "run_id": row["run_id"],
            "seq": row["seq"],
            "status": row["status"],
            "state": json.loads(row["state_json"]) if row["state_json"] else None,
            "start_error": row["start_error"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    # -- Signal receipts --------------------------------------------------------

    def begin_decision(self, case_id: str, proposal_id: str, decision: str) -> dict:
        """Record the intent to send a decision, or return the existing one for this proposal."""
        decision_id = f"{case_id}:{proposal_id}"
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM signal_receipts WHERE case_id = ? AND proposal_id = ?", (case_id, proposal_id)).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO signal_receipts (decision_id, case_id, proposal_id, decision, status, requested_at) "
                    "VALUES (?, ?, ?, ?, 'sending', ?)",
                    (decision_id, case_id, proposal_id, decision, utc_now()),
                )
                row = conn.execute("SELECT * FROM signal_receipts WHERE decision_id = ?", (decision_id,)).fetchone()
        return dict(row)

    def mark_sent(self, decision_id: str) -> dict:
        with self.transaction() as conn:
            conn.execute(
                "UPDATE signal_receipts SET status = 'sent', sent_at = COALESCE(sent_at, ?), send_count = send_count + 1 "
                "WHERE decision_id = ?",
                (utc_now(), decision_id),
            )
            row = conn.execute("SELECT * FROM signal_receipts WHERE decision_id = ?", (decision_id,)).fetchone()
        return dict(row)

    def get_receipt(self, case_id: str, proposal_id: str | None = None) -> dict | None:
        conn = self._connect()
        try:
            if proposal_id:
                row = conn.execute("SELECT * FROM signal_receipts WHERE case_id = ? AND proposal_id = ?", (case_id, proposal_id)).fetchone()
            else:
                row = conn.execute("SELECT * FROM signal_receipts WHERE case_id = ? ORDER BY requested_at DESC LIMIT 1", (case_id,)).fetchone()
        finally:
            conn.close()
        return dict(row) if row else None
