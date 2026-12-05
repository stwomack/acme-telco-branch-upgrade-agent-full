# Demo Run Script: a durable branch upgrade agent

A presenter guide for the branch upgrade demo (two fictional customer sites, St. Louis and Tulsa). Each beat is **Tell** (say this), **Show** (do this), **Tell** (say this). Spoken lines are in quotes so you can rehearse from them. Operator detail and code locations are in RUNBOOK.md.

---

## Overview

**What this demo is:** an AI agent that helps an Acme Telco Business service representative upgrade customer branches. It reads three inventory systems, works out which sites can take the new speed on their existing equipment, and prepares change orders for the representative to approve. Every model call and every tool call is a Temporal Activity inside one Workflow per case.

**What you are proving:** the agent keeps its place and its promises when the systems around it fail. A flaky API, a crashed agent process and a lost order response all happen in front of the room, and the customer still gets exactly one correct order.

**Three takeaways:**

- Failures are retried where they happen. A failing inventory API is retried inside the tool call, and the model is never asked to start over.
- The agent can die at the worst moment and lose nothing. The approval wait lives in Temporal, so the case survives a killed process and finishes when the Worker returns.
- The model advises and code decides. Eligibility and order contents come from recorded evidence in ordinary code, and approval is a human action the model cannot take.

---

## Before you start

```sh
./scripts/start.sh               # live OpenAI
./scripts/start.sh --rehearsal   # offline fallback, same code path
```

- App at http://127.0.0.1:8800 and the Temporal Web UI at http://localhost:8233, side by side.
- A terminal in the project directory for the crash beat.
- Demo controls: St. Louis lookup fault on, the other two off. These are the defaults.

---

## 1. Ask for the upgrade

**Tell:**

> "The person using this is a service representative. A customer has asked for 1 Gbps at two branches, and the representative wants to know which ones can actually take it before anything gets ordered."

**Show:** press **Send** on the prefilled request.

**Tell:**

> "The agent reads the request, then decides which inventory tools to call: current speed, circuit capacity and router capacity, for each site. Each of those is a real HTTP call, and each one runs as a Temporal Activity. Click the case link and you can watch the same calls land in the Temporal Web UI."

---

## 2. A failing API, retried in place

**Tell:**

> "I've made the St. Louis speed lookup fail. It's going to return a 503 four times before it answers."

**Show:** point at the St. Louis `get_current_service_speed` row. Expand it as the attempts arrive.

**Tell:**

> "Every one of those is a real 503 from the service, with the attempt number and the same Activity ID. Temporal is retrying it on a policy we set once: three seconds, then six, then ten. The model asked for this lookup once, and it gets one answer: 50 Mbps. Nobody wrote retry code, and nobody spent tokens asking the model to try again."

---

## 3. The proposal

**Show:** wait for **Awaiting approval**. Point at the Branch summary and the approval card.

**Tell:**

> "St. Louis is on 50 Mbps today, and both its circuit and router can carry a gig, so it qualifies. Tulsa's circuit can, but its router tops out at 100 Mbps, so it's on hold. That decision isn't the model's opinion. It's plain code over the numbers the tools returned, and the order the representative is looking at is built from those same numbers. Zero orders so far. Nothing happens until a person approves."

---

## 4. Kill the agent

**Tell:**

> "This is where agents usually get into trouble. The work is done, and now we're waiting on a human. That might be a minute or it might be after lunch. So let's kill the agent process while it waits."

**Show:** run `./scripts/worker-crash.sh`. Wait for "down". Open Demo controls to show the Worker **Offline**.

**Tell:**

> "That was a SIGKILL, with no cleanup and no warning. The web app and the inventory service are still up, and the case is still right here, because the wait lives in Temporal, not in the process I just killed."

---

## 5. Approve with nothing running

**Show:** click **Approve**, then refresh the browser.

**Tell:**

> "I approved with no agent running, and I refreshed the page to prove there's nothing in memory. It says Approval received by Temporal, and still zero orders. Temporal is holding my decision durably until there's a Worker to act on it."

---

## 6. Bring it back

**Show:** run `./scripts/worker-start.sh`. Point at the receipt card, then the Temporal Web UI.

**Tell:**

> "Same execution, same Run ID. It picks up exactly where it stopped: it doesn't re-ask the model and it doesn't redo any lookups. It reads my approval and submits one order for St. Louis, with the receipt from the order service. Tulsa gets nothing, because Tulsa never qualified."

---

## 7. A lost response, still one order (separate demo)

**Tell:**

> "One more failure, and it's a nasty one. The order system takes the order, then the reply gets lost. A naive retry orders twice."

**Show:** **New case**. In Demo controls, St. Louis fault off and **Lost order response** on. Send, approve at Awaiting approval, keep the Worker running. Expand the submissions row on the receipt.

**Tell:**

> "Two submissions, same key. The first one committed the order and came back as an error. Temporal retried it, and the order service recognized the key and handed back the same receipt. One order."

---

## 8. Other requests (optional)

**Show:** **New case** for each, faults off.

- `Can we take Tulsa only to 100 Mbps?`

> "Only Tulsa gets looked up, and 100 Mbps is exactly its router limit, so it qualifies."

- `Move St. Louis to 50 Mbps.`

> "They already have that. No approval, no order."

- `Upgrade Springfield to 1 Gbps.`

> "That isn't one of this customer's sites, so the agent asks instead of guessing."

---

## Close

> "Three things. The flaky API got retried inside the tool call, and the model never noticed. The agent died mid-approval and finished on the same execution as if nothing happened. And the model advised while code and a human decided, so the customer got exactly one correct order."

---

## Q and A

- **"What if the model itself fails?"** Model calls are Activities too, with their own retry policy. A transient provider error retries; a persistent one stops the case with the reason on screen and zero orders.
- **"Could the model place an order on its own?"** No. It has three read-only tools. Ordering is a Workflow step that runs only after a human approval Signal for that exact proposal.
- **"What stops a double approval or a double click?"** The first valid decision for a proposal wins. Duplicates and conflicting decisions are recorded and ignored, and the order key makes a repeated submission return the same receipt.
- **"Where does the state live while the Worker is down?"** In the Temporal event history. The page reads a copy the Workflow publishes, so it works without the Worker and without a Query.
- **"Why not let the model retry the failed lookup?"** It costs tokens, it's slow, and the model might change its plan. A retry policy on the Activity is predictable and visible.
- **"Is this real OpenAI?"** The mode is labeled on screen. Live mode uses the OpenAI Agents SDK with the Temporal plugin. Rehearsal swaps in a scripted model at the same boundary, so everything else is identical.

---

## If something stalls

- **Stuck on Checking sites with a fault on:** the four retries take about 30 seconds. Expand the row to show attempts arriving.
- **Stuck after restart:** run `./scripts/status.sh`. If the Worker is stopped, run `./scripts/worker-start.sh`.
- **Live model error on screen:** say "the provider is having a moment, which is exactly the kind of failure this handles", then run the same beat in rehearsal: `./scripts/stop.sh` and `./scripts/start.sh --rehearsal`.
- **Unexpected clarification question:** edit the request to name the site and the speed, and send it again.

---

## Reset between runs

- **New case** gives a fresh case with fresh fault counters. Nothing to restart.
- For a clean slate: finish or reject open cases, then `./scripts/stop.sh` and `./scripts/reset.sh --yes`. Temporal history is kept.
