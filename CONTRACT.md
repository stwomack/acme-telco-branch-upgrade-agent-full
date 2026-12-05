# Contract between the web app and the case Workflow

The web app drives the Workflow by these string names only and imports nothing from the `worker` package. Every payload is plain JSON with snake_case keys. `tests/contract` checks that each name and key below exists in `worker/contract.py`.

## Names

| Item | Value |
| --- | --- |
| Workflow type | `BranchUpgradeCase` |
| Task queue | `branch-upgrade` by default, set by `TASK_QUEUE`. Tests use a unique queue per run. |
| Workflow ID | The case ID: `WORKFLOW_ID_PREFIX` (default `case-`) followed by 12 hex characters derived from the submit token. |
| Signal | `submit_decision` |
| Query | `get_case_state`. Diagnostic only. The browser never depends on it, because a Query needs a running Worker. |

## Workflow input

Passed once when the web app starts the case.

| Key | Type | Meaning |
| --- | --- | --- |
| `case_id` | string | Same as the Workflow ID. |
| `request_text` | string | The representative's request, as submitted. |
| `mode` | string | `live` or `rehearsal`. |
| `model` | string | Model name resolved by the web app outside Workflow code, so an open case keeps its model. `scripted-rehearsal` in rehearsal. |
| `faults` | object | `st_louis_current_speed`, `tulsa_router_capacity` and `lost_order_response` booleans. Tests may add `test_switches`. |
| `submit_token` | string | The browser's submission token. |
| `test_behaviors` | object or null | Test-only scripted model behaviors. Rehearsal only. Never set by the presenter screen. |

## Signal `submit_decision`

| Key | Type | Meaning |
| --- | --- | --- |
| `proposal_id` | string | The proposal the decision is for. A decision for any other proposal is ignored. |
| `decision` | string | `approve` or `reject`. |
| `decision_id` | string | `<case_id>:<proposal_id>`. A resend after a failure carries the same value. |

The Workflow applies the first valid decision for the current proposal and records every other decision in `ignored_decisions`. A Signal cannot return an error to its sender, so the web app treats a successful send as "received by Temporal" and shows the decision as processed only after the Workflow publishes `decision.applied`.

## Published case state

The Workflow posts its state to `POST /internal/cases/{case_id}/state` on the web app after every change. The web app keeps only the state with the highest `seq`.

| Key | Meaning |
| --- | --- |
| `case_id` | Workflow ID. |
| `seq` | Increases with every change. Older states are ignored. |
| `status` | `starting`, `investigating`, `needs_clarification`, `awaiting_approval`, `submitting`, `completed`, `rejected`, `blocked` or `error`. |
| `status_detail` | Reserved for a short progress note. |
| `mode` | `live` or `rehearsal`. |
| `model` | Model name from the input. |
| `request_text` | The accepted request. |
| `faults` | The case's fault choices. |
| `interpretation` | The agent's structured reading: `sites`, `requested_speed`, `requested_unit`, `summary`, `clarification_question`. |
| `check` | Plain-code validation of the interpretation: `ok`, `sites`, `requested_mbps`, `clarification`, `unsupported_sites`. |
| `evidence` | Recorded tool results: `tool`, `site`, `lookup`, `status` (`ok`, `missing` or `failed`), `value`, `unit`, `service_id`, `detail`, `activity_id`, `attempt`. |
| `tool_calls` | Every tool choice the model made and what happened to it. |
| `rejected_tool_calls` | Unknown tool names and invalid arguments. |
| `decisions` | Per-site outcome from the decision engine: `outcome`, `reason`, `current_mbps`, `requested_mbps`, `circuit_mbps`, `router_mbps`, `limiting_component`, `limiting_mbps`, `service_id`. |
| `proposal` | `proposal_id`, `case_id` and `lines` (`site`, `site_name`, `service_id`, `old_mbps`, `new_mbps`), or null. |
| `decision` | The applied decision with `applied: true`, or null. |
| `ignored_decisions` | Decisions that were not applied, each with `ignored_because`. |
| `orders` | Receipts returned by the telecom API. |
| `reason` | Why the case finished as it did. |
| `model_calls` | Completed model calls, from the agent run recorded in history. |

## Tool behavior

| Capability | Runs as | Who chooses it | Retries |
| --- | --- | --- | --- |
| `get_current_service_speed(site)` | Activity, exposed to the model with `activity_as_tool` | The model | Temporal Retry Policy: 6 attempts, 3 s initial, x2, 10 s cap. 503 retries, unknown site does not. |
| `get_circuit_capacity(site)` | Activity, exposed with `activity_as_tool` | The model | Same policy. |
| `get_router_capacity(site)` | Activity, exposed with `activity_as_tool` | The model | Same policy. |
| Model call | Activity created by `OpenAIAgentsPlugin` | The agent runner | `ModelActivityParameters`: 4 attempts, 45 s start-to-close. |
| Eligibility and proposal | Plain code in the Workflow over recorded tool results | Nobody: deterministic | None needed. |
| Approval gate | Durable wait for `submit_decision` in the Workflow | The service representative | Not applicable. Survives Worker crashes. |
| `submit_order(order)` | Activity outside the model's reach, after an applied approve | The Workflow | 5 attempts, 1 s initial, x2, 10 s cap. Same key returns the same receipt. |
| `register_case`, `publish_case_state` | Activities | The Workflow | Bounded retries. Publishing never blocks a business step. |

## Web app HTTP API

| Method and path | Purpose |
| --- | --- |
| `POST /api/cases` | Start a case: `submit_token`, `request_text`, `faults`. A repeated token returns the same case. |
| `GET /api/cases/{case_id}` | Case view from the projection and Signal receipts. No Query. |
| `POST /api/cases/{case_id}/decision` | `proposal_id` and `decision`. |
| `GET /api/cases/{case_id}/attempts` | Inventory and order attempt logs, passed through from the telecom API. |
| `GET /api/cases` | Case list. `?open_only=true` lists open cases. |
| `GET /api/worker-status` | Worker availability from the Worker's own status endpoint. |
| `GET /api/config` | Mode, model, Temporal address, Namespace, Web UI base URL and presenter commands. |
| `GET /cases/{case_id}` | The presenter page for a case. The address survives refresh. |
