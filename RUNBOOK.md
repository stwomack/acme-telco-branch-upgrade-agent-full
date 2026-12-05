# Runbook: Branch Upgrade Agent

The operator view of the demo: how to set it up, what to do at each beat, where each beat lives in the code, how to inject faults and what to do when something goes wrong. The spoken lines are in TALK_TRACK.md.

## What it shows

A service representative asks an AI agent to upgrade two fictional customer branches to 1 Gbps. The agent uses three read-only inventory tools, the decision engine works out which sites qualify, and the representative approves the proposal. Along the way:

- A failing inventory API is retried inside one Temporal Activity. The model is never asked to try again.
- The agent Worker is hard-killed at the approval wait. The case waits in Temporal, the approval is accepted while the Worker is down, and the same execution finishes when the Worker returns.
- A lost order response is retried with the same idempotency key, so the order service creates one order.

## Before you start

1. A Temporal Service is running. For local use: `temporal server start-dev --db-filename temporal.db`. The scripts never start or stop it.
2. `./scripts/setup.sh` has run once (network needed for PyPI and Chromium).
3. For live mode, `.env` holds `OPENAI_API_KEY` (see `.env.example`).
4. Two windows side by side: the app at http://127.0.0.1:8800 and the Temporal Web UI at http://localhost:8233. A terminal in the project directory for the crash beat.

## Start it

```sh
./scripts/start.sh               # live OpenAI (default)
./scripts/start.sh --rehearsal   # scripted model, offline, same Workflow and tools
./scripts/status.sh              # what is running, Worker availability, open cases
```

The screen labels the actual mode (Live OpenAI or Scripted rehearsal) next to the title and in Demo controls. A warm start takes a few seconds; the script waits for each process to answer before it prints the URLs.

## The walkthrough

Advance on what the screen shows. The approval wait stays open until you decide, so you can pause there as long as you like.

### 1. Submit the featured request

- **Do:** open Demo controls (top right) and confirm **St. Louis lookup fault** is on, **Tulsa router fault** off and **Lost order response** off. These are the defaults. Close the drawer and press **Send** on the prefilled request.
- **See:** the URL becomes `/cases/<case ID>`, the user message on the right, and a progress card listing each tool call with its site. The St. Louis `get_current_service_speed` row shows HTTP 503 four times, then 50 Mbps on attempt five, roughly 3, 6, 10 and 10 seconds apart. Expand the row for each attempt's HTTP status, time, SDK attempt number and Activity ID. The Branch summary on the left fills in as evidence arrives.
- **Code:**
  - The agent and its three tools: `worker/agent.py` (`build_agent`, `run_agent`, `guarded_tool`) and `worker/workflow.py` (`inventory_tools`, which wraps each Activity with `activity_as_tool`).
  - The retry policy: `worker/workflow.py` `INVENTORY_RETRY` (6 attempts, 3 s initial, x2, 10 s cap) with `INVENTORY_START_TO_CLOSE` and `INVENTORY_SCHEDULE_TO_CLOSE`.
  - One HTTP request per Activity attempt, 503 raised as a retryable failure, HTTP client retries off: `worker/activities.py` `_lookup`.
  - The fault and the attempt log: `services/telecom/app.py` (`/inventory/sites/{site_id}/{lookup_path}`) and `services/telecom/store.py`.
  - The page reads the attempt log through the web app, so it keeps working with the Worker down: `app/main.py` `/api/cases/{case_id}/attempts` and `app/static/app.js` `progressBlock`.

### 2. Read the proposal at Awaiting approval

- **Do:** wait for the status chip to read **Awaiting approval**.
- **See:** St. Louis qualifies for 50 to 1,000 Mbps on SVC-STL-40917. Tulsa is on hold because its router supports 100 Mbps. Every lookup is finished and the order count is 0. The case link opens the same execution in the Temporal Web UI.
- **Code:** eligibility and order contents are plain code over recorded tool results, never model prose: `worker/decision.py` (`decide_site`, `evaluate`). The model has no ordering or approval tool. The durable wait is `workflow.wait_condition` in `BranchUpgradeCase.run` in `worker/workflow.py`.

### 3. Crash the Worker

- **Do:** with the approval card on screen, run `./scripts/worker-crash.sh` (or `make worker-crash`). Wait for it to print that the Worker is down.
- **See:** the script prints the verified PID, sends SIGKILL, confirms the process is gone and prints the restart command. Demo controls shows the Worker **Offline** and the restart command. The proposal and both attempt logs are still on screen. The Temporal Web UI still shows the execution running.
- **Code:** `scripts/ctl.py` `cmd_worker_crash`. Process identity is the PID plus its start time and command line, checked before any signal (`verified_pid`). The Worker status comes from the Worker's own status endpoint, never from a Workflow Query: `worker/__main__.py` and `app/main.py` `/api/worker-status`.

### 4. Approve while the Worker is offline, then refresh

- **Do:** click **Approve**, then refresh the browser.
- **See:** **Approval received by Temporal** with **Orders: 0**. The page survives the refresh because it is rebuilt from the web app's stored case state, not from the Worker.
- **Code:** the Signal and the send receipt: `app/cases.py` `send_decision` (records intent, sends `submit_decision`, marks it sent, safe to repeat). The stored state and its sequence number: `app/store.py` `apply_state`. The Workflow side, which applies only the first valid decision for the current proposal: `worker/workflow.py` `submit_decision` and `_take_decision`.

### 5. Restart the Worker

- **Do:** run `./scripts/worker-start.sh`.
- **See:** within a few seconds the same execution processes the decision and submits the order. The banner reads Approved, a receipt card shows one St. Louis order with its receipt ID, and Tulsa has none. In the Temporal Web UI the Run ID is unchanged and the earlier model and tool Activities were not repeated.
- **Code:** order submission is an Activity outside the model's reach: `worker/activities.py` `submit_order`, keyed by case, site and proposal. The order service creates or replays by key in one transaction: `services/telecom/store.py` `submit_order`.

### 6. Separate order-retry demonstration

- **Do:** click **New case**. In Demo controls turn the St. Louis lookup fault off and **Lost order response** on. Send the featured request, keep the Worker running, and approve when it reaches Awaiting approval.
- **See:** the receipt card's submissions row shows two submissions with the same key: the first committed the order and returned an error, the second returned the same receipt. One order.
- **Code:** `services/telecom/store.py` `submit_order` (outcome `committed_response_lost`, then `replayed`) and `worker/workflow.py` `ORDER_RETRY`.

### 7. Alternate requests

Start a fresh case for each with **New case**, faults off:

| Request | Outcome |
| --- | --- |
| `Can we take Tulsa only to 100 Mbps?` | Tulsa qualifies for 50 to 100 Mbps, at its router limit. Only Tulsa is looked up. |
| `Move St. Louis to 50 Mbps.` | Already at requested speed. No approval, no order. |
| `Set St. Louis to 20 Mbps.` | Downgrade, outside the requested upgrade. No order. |
| `Upgrade our Tulsa branch to 1 Gbps.` | Hold: router 100 Mbps. No approval prompt. |
| `Upgrade the St. Louis branch to 2 Gbps.` | Hold: circuit 1,000 Mbps. No approval prompt. |
| `Upgrade Springfield to 1 Gbps.` | Needs clarification: unsupported site. Edit and resend. |

## Fault injection

All faults are chosen per case in Demo controls before you press Send, and are scoped to that case in the telecom API, so concurrent cases never interfere.

| Control | Effect |
| --- | --- |
| St. Louis lookup fault | `current_service_speed` for St. Louis returns HTTP 503 for its first four requests in the case, then 50 Mbps. On by default. |
| Tulsa router fault | `router_capacity` for Tulsa returns HTTP 503 four times, then 100 Mbps. |
| Lost order response | The first order for each site is committed, then a retryable error is returned once. A repeat with the same key returns the existing receipt. |

All retry demonstrations run with the Worker online. The only scripted crash point is the approval wait.

## Reset and tear down

```sh
./scripts/stop.sh            # stop all three, keep data
./scripts/reset.sh           # explains what a reset clears; changes nothing
./scripts/reset.sh --yes     # clear and reseed this demo's business data
```

Reset refuses while any app process is running, while this demo has an open case in Temporal, or when it cannot check either. Finish or reject open cases first. It clears only the databases in `DATA_DIR`; logs, the saved mode and Temporal history stay.

## When something goes wrong

| Symptom | Check | Fix |
| --- | --- | --- |
| `Temporal is not reachable at ...` on start | Is your Temporal Service running at that address and Namespace? | Start it yourself, or set `TEMPORAL_ADDRESS` and `TEMPORAL_NAMESPACE`. |
| `Live OpenAI mode needs OPENAI_API_KEY` | `.env` or the environment | Add the key, or use `./scripts/start.sh --rehearsal`. |
| `mode mismatch` on start | `./scripts/status.sh` shows the running mode | `./scripts/stop.sh`, then start in the mode you want. |
| `port NNNN is in use` | Another process holds the port | Stop it, or set `WEB_PORT`, `TELECOM_API_PORT` or `WORKER_STATUS_PORT`. |
| Case stays on Checking sites | Demo controls Worker status | If Offline, `./scripts/worker-start.sh`. Lookup retries take up to about 30 s with a fault on. |
| Approval received by Temporal, nothing happens | Worker status | Expected while the Worker is down. `./scripts/worker-start.sh`. |
| Error with a model reason | `DATA_DIR/logs/worker.log` | Live mode: check the key, model name and provider status. The case finished with zero orders; start a new case. |
| `worker-crash.sh` says no verified Worker | `./scripts/status.sh` | The Worker is already down. Restart it. |

Logs are in `DATA_DIR/logs/` (`web.log`, `worker.log`, `telecom-api.log`).
