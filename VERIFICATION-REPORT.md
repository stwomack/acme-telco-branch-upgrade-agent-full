# Verification Report

Results for telecom-branch-upgrade-agent as built and tested on 2026-12-05. Every status below comes from a test or command run on that date. Anything not exercised is marked untested.

**A passing rehearsal does not establish a passing live demo.** Rehearsal mode replaces only the model with a scripted provider. Live mode was exercised separately (A9) and its results are listed on their own.

## Summary

| Area | Result |
| --- | --- |
| Acceptance tests A1 to A15 | All 15 pass. None failed, none blocked. |
| Full suite, rehearsal plus live (`./scripts/test.sh --live`) | 221 passed, 0 failed, 531.8 s |
| Final suite run (`./scripts/test.sh`) | 216 passed, 5 skipped (the live A9 tests, which need `--live`), 0 failed, 511.5 s |
| Live OpenAI (A9) | Pass with `gpt-6-luna` (the default). `gpt-6.1-terra` also passed the two A9 cases. |
| Style check (`./scripts/check-style.sh`) | Clean |

## What was exercised

| Item | Exercised | Untested |
| --- | --- | --- |
| Platform | macOS 26.7.1 on Apple M4 Max (arm64) | Linux (the scripts support it; never run), macOS on Intel, Windows (not supported) |
| Python | 3.13.11 in the project `.venv` | 3.11, 3.12 and 3.14, though `setup.sh` accepts them |
| Temporal Service | Temporal CLI 1.10.0 dev server, Server 1.32.2, UI 2.56.1, at `localhost:7233`, Namespace `default` | Temporal Cloud, self-hosted clusters, other server versions |
| Browser | Playwright Chromium 159.0.8154.6 (revision 1255) | Firefox, Safari, Edge, mobile browsers |
| Live model | `gpt-6-luna` (full A9 and `test.sh --live`), `gpt-6.1-terra` (the two A9 cases only) | Every other OpenAI model, including `gpt-6.2-sol` and `gpt-6.2-astra` |
| Rehearsal model | `scripted-rehearsal` (deterministic provider at the model-call boundary) | Not applicable |

### Installed integration versions

| Package | Version |
| --- | --- |
| temporalio | 1.37.0 |
| temporalio-openai-agents | 2.0.0 |
| openai-agents | 0.24.0 |
| openai | 3.65.0 |
| fastapi | 0.165.2 |
| uvicorn | 0.55.0 |
| httpx | 0.29.0 |
| playwright | 1.65.3 |
| pytest | 9.2.0 |
| pytest-asyncio | 1.5.0 |

The plugin-generated model Activity type is `invoke_model_activity`. The inventory tools are registered Activities `get_current_service_speed`, `get_circuit_capacity` and `get_router_capacity`, exposed to the model with `activity_as_tool`.

## Prerequisites

- macOS or Linux with Python 3.11 or later (tested: macOS, Python 3.13).
- A Temporal Service the presenter runs, for example `temporal server start-dev --db-filename temporal.db`. No script starts, stops or resets it.
- For live mode: `OPENAI_API_KEY` with access to the configured model.

## First-run downloads

`./scripts/setup.sh` downloads, once:

- 60 locked Python packages from PyPI, installed with hash checking. The resulting `.venv` is 342 MB.
- Playwright Chromium revision 1255, its headless shell and ffmpeg: about 586 MB on disk under `~/Library/Caches/ms-playwright` (377 MB, 206 MB and 3 MB).

After setup, rehearsal mode and the test suite need no network access other than the connection to Temporal. Live mode needs access to the OpenAI API.

## Startup times

| Measurement | Result | How |
| --- | --- | --- |
| Warm start, rehearsal, default ports | 2.32 s | `./scripts/stop.sh` then timed `./scripts/start.sh --rehearsal` |
| Warm start, live, default ports | 3.22 s | Same with `--live`. Includes the OpenAI model check. |
| Cold start from an empty data directory, rehearsal | 2.25 s | A10 |
| Warm start in A10 after a full stop | 2.27 s | A10 |
| Five-minute path, empty data directory to completed order | 39.9 s after setup (start 2.3 s, path 37.7 s) | A10 |

## Commands executed

```sh
./scripts/setup.sh
./scripts/start.sh --rehearsal
./scripts/start.sh --live
./scripts/status.sh
./scripts/worker-crash.sh
./scripts/worker-start.sh
./scripts/worker-stop.sh
./scripts/web-start.sh            ./scripts/web-stop.sh
./scripts/telecom-api-start.sh    ./scripts/telecom-api-stop.sh
./scripts/stop.sh
./scripts/reset.sh                ./scripts/reset.sh --yes
./scripts/test.sh
./scripts/test.sh --live
./scripts/check-style.sh
make setup up rehearsal down status test reset worker-start worker-stop worker-crash   # through A14, with stub scripts
```

Each acceptance test was also run on its own with `.venv/bin/pytest <folder> -q -k test_aNN_`.

## Results by acceptance ID

| ID | Status | Tests | Evidence |
| --- | --- | --- | --- |
| A1 | Pass | `tests/browser/test_a01_main_path.py` | In Chromium from a fresh rehearsal stack: both site cards show 50 Mbps subscribed, 1,000 Mbps requested and the exact limits (St. Louis circuit 1,000 and router 2,000; Tulsa circuit 1,000 and router 100). One proposal line, St. Louis 50 to 1,000 Mbps on SVC-STL-40917. Zero orders on screen and in the telecom API store before approval. After approval, one persisted order with the on-screen receipt. |
| A2 | Pass | `tests/recovery/test_a02_crash_at_approval.py`, `tests/approval/test_approval.py::test_a2_offline_approval_without_queries` | At visible Awaiting approval with no active lookup: `worker-crash.sh` SIGKILLs the verified PID while the web app, telecom API and Temporal stay up. Approve offline and refresh: "Approval received by Temporal", 0 orders, zero submission attempts. After `worker-start.sh`: same Run ID, one Signal, one applied decision, unchanged `invoke_model_activity` and lookup Activity counts in history, every lookup attempt before the crash, one St. Louis and zero Tulsa orders. |
| A3 | Pass | `tests/e2e/test_a03_lost_order_response.py` (2) | Lost response alone, Worker up: attempt 1 HTTP 503 `committed_response_lost`, attempt 2 HTTP 200 `replayed`, same order key, receipt and Activity ID (SDK attempts 1 and 2). Store: St. Louis 1, Tulsa 0. With injection off: one HTTP 201 submission. |
| A4 | Pass | `tests/e2e/test_a04_duplicates.py` (3), `tests/app/test_web_app.py` (2), `tests/approval/test_approval.py` (2) | Browser double-click on Send and Approve gives one case and one order. Four concurrent same-token starts give one case and one Run ID. Three concurrent approvals give one order; a later reject is refused (409). Duplicate, conflicting and stale Signals sent straight to Temporal while the Worker is stopped: first applied, three recorded in `ignored_decisions`, one order. |
| A5 | Pass | `tests/e2e/test_a05_reject_and_blocked.py` (2), `tests/approval/test_approval.py` (3) | Reject: status rejected, zero orders and zero submission attempts. Tulsa at 1 Gbps: blocked by router at 100 Mbps. St. Louis at 2 Gbps: blocked by circuit at 1,000 Mbps. Neither has a proposal or approval prompt, and both have zero orders. |
| A6 | Pass | `tests/e2e/test_a06_requests.py` (3) | "Can we take Tulsa only to 100 Mbps?": only Tulsa queried, proposal 50 to 100 Mbps on SVC-TUL-52803, one Tulsa order after approval. Missing speed, missing site and unknown site (Springfield): needs clarification, no lookups, no orders. Missing router inventory: hold, no orders. |
| A7 | Pass | `tests/e2e/test_a07_failures.py`, `tests/workflow/test_case_workflow.py` (4) | Transient model failure: the same model Activity succeeds on attempt 3 of 4. Model always failing: error with the provider reason. Invalid tool name, invalid arguments and repeats: error naming the budget, repeats answered from the record. Lookup unavailable for all 6 attempts in one Activity: hold with "router capacity could not be verified". Each shows its reason on screen and leaves zero orders. |
| A8 | Pass | `tests/lifecycle/test_a08_lifecycle.py` (10), `tests/lifecycle/test_a08_restart_and_reset.py` (3) | All three processes stopped at the approval wait while Temporal stays reachable; after restart the same run is approved and completes. `test.sh` run beside an open presenter case leaves its processes, state, attempt log and Run ID unchanged, and the case is then approved. Independent component start and stop, repeated starts and stops, stale and recycled PID files, occupied port with cleanup limited to that invocation, and an unused Temporal port failing clearly with nothing launched there. Reset explains without `--yes` and refuses in each of these cases: app running, open case, Temporal unreachable, unreadable database. Its scope is one data directory, and Temporal history is retained. |
| A9 | Pass | `tests/live/test_a09_live.py` (5), run by `./scripts/test.sh --live` | Model `gpt-6-luna`. Main request: 6 valid tool calls, none rejected, all evidence ok, St. Louis eligible, Tulsa held by router 100 Mbps, one St. Louis order after approval. Tulsa paraphrase ("Could you see whether just the Tulsa office can move up to 100 megabits on the gear it has today?"): only Tulsa queried, 50 to 100 Mbps, one Tulsa order. Two `invoke_model_activity` per case (the model requested all lookups in one turn). Unavailable model and rejected key fail `start.sh --live` with specific errors. Details below. |
| A10 | Pass | `tests/browser/test_a10_rehearsal.py` | Full path in Chromium from an empty data directory with the documented commands, then a warm restart and a second fresh case. Timings above, IDs below. Rough edges found and fixed during the build: a 10 s resume after restart (sticky queue timeout, now 2 s), the approval banner landing off screen after a refresh, and "order(s)" wording. One remaining note: while the web app is stopped, an open page logs connection-refused errors in the browser console, with nothing on screen. |
| A11 | Pass | `tests/e2e/test_a11_no_upgrade_needed.py` | St. Louis at 50 Mbps: "Already at requested speed". At 20 Mbps: "Downgrade, outside the requested upgrade". Unavailable current-speed record: "Eligibility unknown". Each with zero orders and no approval prompt. |
| A12 | Pass | `tests/e2e/test_a12_lookup_faults.py`, `tests/workflow/test_case_workflow.py::test_a12_both_faults_retry_inside_one_activity` | Both faults, Worker running: each faulted lookup shows HTTP 503, 503, 503, 503, then 200 under SDK attempts 1 to 5 with one Activity ID. Six lookup Activities in history, correct evidence, the same proposal and model call count as the fault-off case, and every model Activity on attempt 1. Fault-off case: every lookup is request 1, attempt 1, HTTP 200. Counters are per case and tool. |
| A13 | Pass | `tests/browser/test_a13_canonical_comparison.py` | Reference rendered at the pinned commit `5c81ec37c96767a885901d7a08bc3467b485fadb`, served statically with its backend stubbed. At 1440 by 960: 76 computed style values across 16 matching elements all equal; chat 760 px centered at the same x, rail at x = 0, composer 760 px. At 390 px: no horizontal scroll at opening, approval, drawer or receipt; evidence, the five retry rows, Approve and Reject reachable; no wrapped values or tool names. Screenshots listed below. |
| A14 | Pass | `tests/make/test_a14_makefile.py` (22) | Every Makefile target runs its script with the right arguments and returns its exit code (0 and 3 tested). |
| A15 | Pass | `tests/contract/test_a15_contract_names.py` (7) | Every Signal, Query and payload key in CONTRACT.md exists in the worker constants. The web app imports nothing from the worker package. |

### A9 details

| Field | Main request | Tulsa-only paraphrase |
| --- | --- | --- |
| Model ID | `gpt-6-luna` | `gpt-6-luna` |
| Workflow ID | `test-live-7fe4acf0-1175787dbbff` | `test-live-7fe4acf0-7f53732d4db8` |
| Run ID | `01a24801-8572-7d8c-bfdc-5c07b0d0a5e1` | `01a24801-9dd5-76ed-9c37-f97d9c6ef5e1` |
| Interpreted | St. Louis and Tulsa, 1.0 Gbps | Tulsa, 100 Mbps |
| Activities in history | `invoke_model_activity` 2, `get_current_service_speed` 2, `get_circuit_capacity` 2, `get_router_capacity` 2, `submit_order` 1 | `invoke_model_activity` 2, one of each lookup, `submit_order` 1 |
| Tool results | St. Louis 50, 1,000, 2,000 Mbps; Tulsa 50, 1,000, 100 Mbps (Tulsa router returned before circuit) | Tulsa 50, 1,000, 100 Mbps |
| Outcome | St. Louis eligible, Tulsa held by router; completed | Tulsa eligible; completed |
| Order | `ORD-03EA8262` St. Louis SVC-STL-40917, 50 to 1,000 Mbps | `ORD-C6A11F98` Tulsa SVC-TUL-52803, 50 to 100 Mbps |
| Time to proposal | 5.2 s | 3.1 s |

Credential handling: the key was not found in Temporal history, logs, SQLite files, web app responses or the run record. The web app process reports no key in its environment, and only the Worker process receives it. No tracked file contains the key.

Model choice: OpenAI's model documentation lists `gpt-6-luna` with function calling and structured outputs on the Responses API. In a head-to-head run of the two A9 cases, `gpt-6-luna` reached the proposal in 6.2 s and 4.1 s, and `gpt-6.1-terra` in 6.2 s and 10.3 s. Both passed.

## Sample case and receipt

| | Value |
| --- | --- |
| Case (rehearsal, A10, crash at approval) | Workflow ID `test-a10-e53d331b-75998fa4d78d`, Run ID `01a24813-b9d3-7591-bbfc-bcf2e03ce368` |
| Order receipt | `ORD-48698D7A`, order key `test-a10-e53d331b-75998fa4d78d:st-louis:prop-d08ca8d8c692`, SVC-STL-40917, 50 to 1,000 Mbps, one submission |
| Second fresh case (warm stack) | `test-a10-e53d331b-a834094bdef2`, receipt `ORD-4F238563` |
| Live case (A9) | `test-live-7fe4acf0-1175787dbbff`, receipt `ORD-03EA8262` |

Test cases use their own task queue and Workflow ID prefix. A presenter case would look like `case-` followed by 12 hex characters on the `branch-upgrade` queue.

## A13 screenshots

Captured at 1440 by 960 (desktop) and 390 by 844 (narrow), stored in `verification/a13/`:

| State | Reference (canonical, pinned) | Presenter screen |
| --- | --- | --- |
| Opening prompt | `reference-desktop-opening.png`, `reference-narrow-opening.png` | `presenter-desktop-opening.png`, `presenter-narrow-opening.png` |
| Conversation and retry log | `reference-desktop-conversation.png`, `reference-narrow-conversation.png` | `presenter-desktop-retry-log.png`, `presenter-desktop-retry-log-complete.png`, `presenter-narrow-retry-log.png` |
| Branch evidence | (itinerary rail in the conversation capture) | `presenter-narrow-evidence.png` |
| Approval | (approval card in the conversation capture) | `presenter-desktop-approval.png`, `presenter-narrow-approval.png` |
| Receipt | (none in the reference) | `presenter-desktop-receipt.png`, `presenter-narrow-receipt.png` |
| Controls drawer | `reference-desktop-drawer.png`, `reference-narrow-drawer.png` | `presenter-desktop-drawer.png`, `presenter-narrow-drawer.png` |

The full comparison table is `verification/a13-comparison.json`. A10 captures of the crash beat are in `verification/a10/`, and the A9 and A10 run records are `verification/a09-live.json` and `verification/a10-rehearsal.json`.

Comparison limits: the reference content is the travel demo, so the comparison covers styles and layout, not wording. At narrow width, both pages float the top buttons over scrolled content; this is inherited from the source and kept.

## Known limitations

- Linux, other Python versions, other browsers, other Temporal deployments and every model other than `gpt-6-luna` and `gpt-6.1-terra` are untested.
- Live results depend on the OpenAI service and the model's behavior on the day. The A9 tests assert outcomes and valid tool use, not wording or call order, but a model change upstream can still alter results. Rerun `./scripts/test.sh --live` before a live presentation.
- The rehearsal provider is deterministic and handles the documented requests and simple paraphrases. Free-form requests far outside them are a live-mode feature.

## Final run

The last `./scripts/test.sh` of the build, run 2026-12-05 with all stories complete:

| Item | Value |
| --- | --- |
| Run ID, task queue, Workflow ID prefix | `1dd58fed`, `test-run-1dd58fed`, `test-run-1dd58fed-` |
| Temporal | reachable, server 1.32.2 |
| Result | 216 passed, 5 skipped, 0 failed in 511.5 s; `test.sh: passed`, exit 0 |
| Skipped | the five tests in `tests/live/test_a09_live.py`, which run only with `./scripts/test.sh --live` |
| Live suite | `./scripts/test.sh --live` earlier the same day: 221 passed, 0 failed, 531.8 s |

The A10 and A13 tests rewrote their records under `test-results/` during this run. The values in this report come from the copies committed under `verification/`. The A10 and A13 copies were recaptured after the rebrand to the fictional Acme Telco name, in a passing run of the browser tests (3 passed).
