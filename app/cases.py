"""Case decisions and the browser view of a case.

The web app drives the Workflow by string names (see CONTRACT.md) and imports
nothing from the worker package.
"""

from __future__ import annotations

from temporalio.client import Client

from app.store import CaseStore

SIGNAL_SUBMIT_DECISION = "submit_decision"
DECISIONS = ("approve", "reject")

DECISION_NONE = "none"
DECISION_SENDING = "sending"
DECISION_QUEUED = "queued"  # Temporal accepted the Signal; the Workflow has not handled it yet
DECISION_PROCESSED = "processed"  # the Workflow published that it applied the decision

DECISION_LABELS = {
    DECISION_NONE: "",
    DECISION_SENDING: "Sending decision",
    DECISION_QUEUED: "Approval received by Temporal",
    DECISION_PROCESSED: "Decision processed",
}


class DecisionRefused(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


async def send_decision(client: Client, store: CaseStore, case_id: str, proposal_id: str, decision: str) -> dict:
    """Send the decision Signal once per proposal, safely repeatable.

    1. Record the intent (decision_id = case:proposal) before sending.
    2. Send the Signal. Temporal accepting it is all a send means.
    3. Mark the receipt sent.
    A crash between 2 and 3 leaves the receipt in 'sending'; the next call
    sends the same decision_id again and the Workflow applies only the first.
    A later decision that conflicts with the recorded one is refused here and,
    if it reached the Workflow some other way, ignored there.
    """
    if decision not in DECISIONS:
        raise DecisionRefused(f"decision must be one of {DECISIONS}", 422)
    case = store.get_case(case_id)
    if case is None:
        raise DecisionRefused("unknown case", 404)
    state = case["state"] or {}
    proposal = state.get("proposal")
    if not proposal or proposal.get("proposal_id") != proposal_id:
        raise DecisionRefused("the decision does not match the case's current proposal")
    receipt = store.begin_decision(case_id, proposal_id, decision)
    if receipt["decision"] != decision:
        raise DecisionRefused(f"a {receipt['decision']} decision was already recorded for this proposal")
    if receipt["status"] == "sent":
        return receipt
    payload = {"proposal_id": proposal_id, "decision": decision, "decision_id": receipt["decision_id"]}
    await client.get_workflow_handle(case_id).signal(SIGNAL_SUBMIT_DECISION, payload)
    return store.mark_sent(receipt["decision_id"])


def decision_status(state: dict | None, receipt: dict | None) -> str:
    if state and (state.get("decision") or {}).get("applied"):
        return DECISION_PROCESSED
    if receipt is None:
        return DECISION_NONE
    return DECISION_QUEUED if receipt["status"] == "sent" else DECISION_SENDING


def case_view(store: CaseStore, case_id: str) -> dict | None:
    """Everything the browser needs, from the projection and receipts alone (no Query)."""
    case = store.get_case(case_id)
    if case is None:
        return None
    state = case["state"] or {}
    proposal = state.get("proposal")
    receipt = store.get_receipt(case_id, proposal["proposal_id"]) if proposal else None
    status = decision_status(state, receipt)
    return {
        "case_id": case_id,
        "run_id": case["run_id"],
        "status": case["status"],
        "request_text": case["request_text"],
        "mode": case["mode"],
        "model": case["model"],
        "faults": case["faults"],
        "start_error": case["start_error"],
        "state": state,
        "decision_status": status,
        "decision_label": DECISION_LABELS[status],
        "receipt": receipt,
        "order_count": len(state.get("orders") or []),
        "updated_at": case["updated_at"],
    }
