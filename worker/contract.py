"""Names and payload keys shared with the web app through CONTRACT.md.

The web app does not import this module. It uses the same strings, and a test
checks that CONTRACT.md and these constants agree.
"""

from shared.modes import MODE_LIVE, MODE_REHEARSAL  # noqa: F401

WORKFLOW_TYPE = "BranchUpgradeCase"
SIGNAL_SUBMIT_DECISION = "submit_decision"
QUERY_CASE_STATE = "get_case_state"

# Case statuses
STATUS_STARTING = "starting"
STATUS_INVESTIGATING = "investigating"
STATUS_NEEDS_CLARIFICATION = "needs_clarification"
STATUS_AWAITING_APPROVAL = "awaiting_approval"
STATUS_SUBMITTING = "submitting"
STATUS_COMPLETED = "completed"
STATUS_REJECTED = "rejected"
STATUS_BLOCKED = "blocked"
STATUS_ERROR = "error"
TERMINAL_STATUSES = (STATUS_NEEDS_CLARIFICATION, STATUS_COMPLETED, STATUS_REJECTED, STATUS_BLOCKED, STATUS_ERROR)

DECISION_APPROVE = "approve"
DECISION_REJECT = "reject"

# Workflow input keys
INPUT_KEYS = ("case_id", "request_text", "mode", "model", "faults", "submit_token", "test_behaviors")
# Decision Signal payload keys
DECISION_KEYS = ("proposal_id", "decision", "decision_id")
# Published case state keys
STATE_KEYS = (
    "case_id",
    "seq",
    "status",
    "status_detail",
    "mode",
    "model",
    "request_text",
    "faults",
    "interpretation",
    "check",
    "evidence",
    "tool_calls",
    "rejected_tool_calls",
    "decisions",
    "proposal",
    "decision",
    "ignored_decisions",
    "orders",
    "reason",
    "model_calls",
)
