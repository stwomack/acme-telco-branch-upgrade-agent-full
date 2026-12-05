"""BranchUpgradeCase: one Workflow per case. Deterministic, no I/O.

The agent runs through Runner.run. The plugin turns each model call into an
Activity, and the three inventory tools are Activities via activity_as_tool.
Eligibility comes from the decision engine over recorded tool results. Order
submission is an Activity the model cannot reach, run only after an approved
decision for the current proposal.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError

with workflow.unsafe.imports_passed_through():
    from agents.exceptions import AgentsException
    from temporalio.openai_agents import AgentsWorkflowError
    from temporalio.openai_agents.workflow import activity_as_tool

    from worker import activities as acts
    from worker import contract as c
    from worker.agent import run_agent
    from worker.decision import evaluate, order_request

# Inventory reads: six attempts including the first, 3 s initial delay, x2, 10 s cap.
# Delays between attempts: 3, 6, 10, 10, 10 seconds.
INVENTORY_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=3),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=10),
    maximum_attempts=6,
    non_retryable_error_types=acts.NON_RETRYABLE_TYPES,
)
INVENTORY_START_TO_CLOSE = timedelta(seconds=5)
# 39 s of backoff plus six 5 s attempts is 69 s; leave headroom.
INVENTORY_SCHEDULE_TO_CLOSE = timedelta(seconds=90)

ORDER_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=10),
    maximum_attempts=5,
    non_retryable_error_types=acts.NON_RETRYABLE_TYPES,
)
ORDER_START_TO_CLOSE = timedelta(seconds=10)
ORDER_SCHEDULE_TO_CLOSE = timedelta(seconds=90)

# Publishing to the web app is best effort per state, retried until it lands or the budget ends.
PUBLISH_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=10),
    non_retryable_error_types=acts.NON_RETRYABLE_TYPES,
)
PUBLISH_START_TO_CLOSE = timedelta(seconds=5)
PUBLISH_SCHEDULE_TO_CLOSE = timedelta(minutes=10)
FINAL_PUBLISH_WAIT = timedelta(seconds=20)

REGISTER_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=5),
    maximum_attempts=10,
    non_retryable_error_types=acts.NON_RETRYABLE_TYPES,
)


def inventory_tools() -> list:
    return [
        activity_as_tool(
            fn,
            start_to_close_timeout=INVENTORY_START_TO_CLOSE,
            schedule_to_close_timeout=INVENTORY_SCHEDULE_TO_CLOSE,
            retry_policy=INVENTORY_RETRY,
        )
        for fn in acts.INVENTORY_ACTIVITIES
    ]


def _failure_reason(exc: BaseException) -> str:
    messages = []
    cur: BaseException | None = exc
    while cur is not None and len(messages) < 6:
        text = str(cur).strip()
        if text:
            messages.append(text)
        cur = cur.__cause__
    return messages[-1] if messages else type(exc).__name__


@workflow.defn(name=c.WORKFLOW_TYPE)
class BranchUpgradeCase:
    def __init__(self) -> None:
        self._state: dict[str, Any] = {k: None for k in c.STATE_KEYS}
        self._state.update(seq=0, status=c.STATUS_STARTING, orders=[], ignored_decisions=[], model_calls=0)
        self._pending: list[dict] = []
        self._publishes: list[Any] = []

    # -- state ----------------------------------------------------------------

    def _set(self, **changes: Any) -> None:
        """Change state and publish it. Each publish carries a higher seq, so the
        web app keeps only the newest state even if publishes land out of order."""
        self._state.update(changes)
        self._state["seq"] += 1
        handle = workflow.start_activity(
            acts.publish_case_state,
            dict(self._state),
            start_to_close_timeout=PUBLISH_START_TO_CLOSE,
            schedule_to_close_timeout=PUBLISH_SCHEDULE_TO_CLOSE,
            retry_policy=PUBLISH_RETRY,
        )
        handle.add_done_callback(_consume_result)
        self._publishes = [h for h in self._publishes if not h.done()] + [handle]

    def _on_tool_result(self, result: dict) -> None:
        self._set(evidence=[*(self._state["evidence"] or []), result])

    @workflow.query(name=c.QUERY_CASE_STATE)
    def get_case_state(self) -> dict:
        return dict(self._state)

    # -- decision Signal ------------------------------------------------------

    @workflow.signal(name=c.SIGNAL_SUBMIT_DECISION)
    def submit_decision(self, payload: dict) -> None:
        self._pending.append(dict(payload or {}))

    def _take_decision(self) -> dict | None:
        """Apply the first valid decision for the current proposal; record the rest as ignored."""
        proposal = self._state["proposal"]
        while self._pending:
            d = self._pending.pop(0)
            why = None
            if self._state["decision"] is not None:
                why = "a decision was already applied"
            elif proposal is None or d.get("proposal_id") != proposal["proposal_id"]:
                why = "the decision is for a different proposal"
            elif d.get("decision") not in (c.DECISION_APPROVE, c.DECISION_REJECT):
                why = "unknown decision"
            if why:
                self._state["ignored_decisions"].append({**d, "ignored_because": why})
                continue
            return d
        return None

    # -- run ------------------------------------------------------------------

    @workflow.run
    async def run(self, inp: dict) -> dict:
        case_id = workflow.info().workflow_id
        mode = inp.get("mode", c.MODE_LIVE)
        test_behaviors = inp.get("test_behaviors") if mode == c.MODE_REHEARSAL else None
        self._set(
            case_id=case_id,
            mode=mode,
            model=inp.get("model"),
            request_text=inp.get("request_text", ""),
            faults=inp.get("faults") or {},
            status=c.STATUS_INVESTIGATING,
        )

        await workflow.execute_activity(
            acts.register_case,
            args=[case_id, self._state["faults"]],
            start_to_close_timeout=timedelta(seconds=5),
            schedule_to_close_timeout=timedelta(seconds=60),
            retry_policy=REGISTER_RETRY,
        )

        try:
            outcome = await run_agent(
                self._state["request_text"],
                inventory_tools(),
                model=inp.get("model"),
                test_behaviors=test_behaviors,
                on_result=self._on_tool_result,
            )
        except (AgentsWorkflowError, ActivityError, ApplicationError, AgentsException) as exc:
            return await self._finish(c.STATUS_ERROR, f"The agent could not finish: {_failure_reason(exc)}")

        ledger = outcome.ledger
        self._set(
            interpretation=outcome.interpretation,
            check=outcome.check,
            evidence=ledger["results"],
            tool_calls=ledger["calls"],
            rejected_tool_calls=ledger["rejected"],
            model_calls=outcome.model_calls,
        )
        if outcome.status == "error":
            return await self._finish(c.STATUS_ERROR, outcome.error or "The agent stopped.")
        if outcome.status == "clarification":
            return await self._finish(c.STATUS_NEEDS_CLARIFICATION, outcome.check["clarification"])

        result = evaluate(case_id, outcome.check["sites"], outcome.check["requested_mbps"], ledger["results"])
        self._set(decisions=result["decisions"], proposal=result["proposal"])
        if result["proposal"] is None:
            return await self._finish(c.STATUS_BLOCKED, " ".join(result["reasons"]))

        self._set(status=c.STATUS_AWAITING_APPROVAL)
        decision = None
        while decision is None:
            await workflow.wait_condition(lambda: bool(self._pending))
            decision = self._take_decision()
        self._set(decision={**decision, "applied": True})

        if decision["decision"] == c.DECISION_REJECT:
            return await self._finish(c.STATUS_REJECTED, "The service representative rejected the proposal. No orders were submitted.")

        self._set(status=c.STATUS_SUBMITTING)
        proposal = self._state["proposal"]
        orders = []
        for line in proposal["lines"]:
            try:
                receipt = await workflow.execute_activity(
                    acts.submit_order,
                    order_request(case_id, proposal, line),
                    start_to_close_timeout=ORDER_START_TO_CLOSE,
                    schedule_to_close_timeout=ORDER_SCHEDULE_TO_CLOSE,
                    retry_policy=ORDER_RETRY,
                )
            except ActivityError as exc:
                self._set(orders=orders)
                return await self._finish(c.STATUS_ERROR, f"Order submission for {line['site_name']} failed: {_failure_reason(exc)}")
            orders.append(receipt)
            self._set(orders=list(orders))
        return await self._finish(c.STATUS_COMPLETED, f"Submitted {len(orders)} order{'' if len(orders) == 1 else 's'}.")

    async def _finish(self, status: str, reason: str) -> dict:
        while self._pending:
            d = self._pending.pop(0)
            self._state["ignored_decisions"].append({**d, "ignored_because": "the case no longer accepts decisions"})
        self._set(status=status, reason=reason)
        try:
            await workflow.wait_condition(lambda: all(h.done() for h in self._publishes), timeout=FINAL_PUBLISH_WAIT)
        except TimeoutError:
            workflow.logger.warning("final state publish did not land within %s", FINAL_PUBLISH_WAIT)
        return dict(self._state)


def _consume_result(handle: Any) -> None:
    """Retrieve a finished publish's outcome so a failure is logged, not raised."""
    if handle.cancelled():
        return
    exc = handle.exception()
    if exc is not None:
        workflow.logger.warning("publish_case_state failed: %s", exc)
