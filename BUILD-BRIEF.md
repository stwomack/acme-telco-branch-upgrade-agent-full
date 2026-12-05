# Build brief | Acme Telco Business branch upgrade agent

## Assignment

Build and test a local, presenter-ready AI agent demo in a repository named `telecom-branch-upgrade-agent`. Start from this brief. The earlier Python prototype is optional reference material. Deliver the working application, operating scripts, automated tests, a five-minute presenter guide, and a report of what actually passed. Use the Temporal developer skill if installed and verify SDK and CLI behavior against the official documentation for the versions you pin.

## Audience and opening

The scenario is a conversational interface for business service representatives combined with customer device configuration. The sites, capacities, orders and operator are fictional.

The presenter plays an Acme Telco Business service representative. A customer’s IT manager has asked the representative to upgrade each eligible branch using its existing equipment. The representative uses the internal agent to check the two branches, reviews the proposed changes and approves submission on the customer’s behalf. This approval is the representative’s release of the prepared order. The customer’s request is already on the case.

Open the browser with a request ready to send:

> My customer wants 1 Gbps at their St. Louis and Tulsa branches. Which sites can we upgrade using their existing equipment? Prepare the eligible orders for my review.

The audience should see the agent gather evidence, explain why the branches have different outcomes, and carry an approved change through an interruption. The business outcome is a submitted demo order. Do not imply the network configuration was actually changed.

## Five-minute presenter path

Advance on the visible case state. The approval wait stays open until the representative decides, so the presenter can pause there as long as needed.

| Presenter action | What the audience sees |
| --- | --- |
| Submit the featured request with the St. Louis lookup fault enabled. Leave the Worker running. | The agent checks both branches. The St. Louis service-speed API returns four HTTP 503 responses before returning 50 Mbps on attempt five. Expand the five recorded attempts at any time. |
| Open the proposal when the case shows **Awaiting approval**. | St. Louis qualifies for 50 to 1,000 Mbps. Tulsa is limited by its 100 Mbps router. All lookups are finished and the order count is zero. |
| With the approval card on screen, run `./scripts/worker-crash.sh`. Wait for the script to confirm the Worker is down. | The web app, Temporal Service and telecom API stay up. The St. Louis proposal is still available. |
| Click **Approve** while the Worker is offline, then refresh the browser. | The page shows **Approval received by Temporal** and **0 orders**. The representative can leave the page here while discussing what happened. |
| Run `./scripts/worker-start.sh`. | The same execution processes the decision and submits the order. Show one St. Louis receipt and zero Tulsa orders. |

Separate order-retry demonstration: start a fresh case with **Lost order response** enabled and lookup faults off. Keep the Worker running throughout. Approve the proposal and show that the order service received two submissions with the same key and created one order.

Alternate business requests: **Tulsa only at 100 Mbps** qualifies for a 50 to 100 Mbps upgrade. **St. Louis at 50 Mbps** returns “Already at requested speed” and creates no order. Start a fresh case for each.

## Product behavior

1. Accept the operator's request as editable text. In live mode the model interprets the requested sites and speed, chooses inventory tools, and uses the returned evidence to prepare a short recommendation. Support paraphrases, single-site and two-site requests, and Mbps/Gbps conversion. Echo the interpreted sites and speed alongside the proposal. Missing sites, missing speed or unsupported sites require clarification before proceeding. A user can edit and resubmit.
2. Expose three read-only model tools for the requested sites: `get_current_service_speed(site)` reads the subscribed speed on the existing service record, `get_circuit_capacity(site)` reads the carrier connection limit, and `get_router_capacity(site)` reads the installed router limit. Make each a real local HTTP call executed by a separate Temporal Activity invocation. Subscribed speed is the rate the customer buys. The two capacity values describe the equipment limits. Keep these fictional fixtures in one place.

   | Site | Subscribed today | Circuit limit | Router limit | At the featured request of 1,000 Mbps |
   | --- | ---: | ---: | ---: | --- |
   | St. Louis | 50 Mbps | 1,000 Mbps | 2,000 Mbps | Prepare a change from 50 to 1,000 Mbps. |
   | Tulsa | 50 Mbps | 1,000 Mbps | 100 Mbps | Hold. The router must be upgraded first. |

3. Decide the outcome per site in ordinary code. Missing current speed means eligibility is unknown. If the requested speed equals the subscribed speed, return “Already at requested speed.” A lower speed is a downgrade and is outside the requested upgrade. For a higher speed require verified values for both capacity limits. Prepare a change only if both meet or exceed the target. Show the current, requested and limiting speeds with units. Include the existing service identifier and old/new speeds on the proposal and receipt. If no site needs and qualifies for an upgrade, finish with reasons and zero orders. A new case reads the current subscription from the service fixture. Submitting a change order does not activate it or update the subscribed speed.

   Bind recommendations and order contents to structured evidence. The model may choose tool order and explain findings. It has no ordering or approval tool. Validate output, bound repeated tool choices and surface exhausted failures to the operator. A temporary service failure is retried inside the same tool Activity. It does not require a new model decision.

4. Bind approval to a case and its specific proposal. Accept the first valid approve/reject decision for that proposal. A double click, duplicate Signal or later conflicting decision must not create more work. Rejection and all-sites-blocked outcomes produce zero orders. When all sites are blocked, finish with the reasons without asking for approval.
5. Let the presenter select **Lost order response** when opening a case. Leave it off in the featured walkthrough and enable it for the separate order-retry demonstration. After committing the first order for that case/site, the order service returns a retryable error once. A repeat submission returns the existing receipt. Track actual attempts and orders separately in persistent storage. Scope the fault to the case so concurrent demos cannot interfere.
6. Provide **Live OpenAI** as the default presenter mode and **Scripted rehearsal** as an explicit option for offline demonstrations and automated tests. Both use the OpenAI Agents SDK runner, the Temporal integration, the same inventory tools and the same approval and order paths. Substitute a deterministic model provider at the model-call boundary for rehearsal, including scripted tool calls and tool results. Disable external tracing/export in rehearsal. It must run without an OpenAI key or external model traffic after dependency setup. Show the actual mode on screen. If live mode fails, surface the error.
7. Offer per-case fault choices for **St. Louis current service speed** and **Tulsa router capacity**. Each selected endpoint returns real HTTP 503 responses for its first four requests for that lookup, then HTTP 200 with its fixture value on request five. Default to the St. Louis fault for the featured case. Let the presenter enable both or neither. Persist each counter and attempt log atomically in the downstream service, keyed by case, site and lookup. New cases begin with fresh counters. The browser reads the service's attempt log independently of the Worker.

## Application and implementation

Run three native Python processes on macOS or Linux. The **web app** serves the presenter screen and sends starts and Signals to Temporal. The **agent Worker** runs the case Workflow and its Activities. The **telecom API** serves the simulated subscription, circuit, router and order endpoints and records downstream attempts. Keeping the telecom API separate lets the presenter kill the agent while inventory evidence and order receipts remain available. Pin dependencies and document the platforms actually tested.

**Temporal is presenter-managed.** Assume an already running service at `localhost:7233` in the `default` Namespace. Let the presenter override the address, Namespace and Web UI base URL. App scripts and tests may connect to Temporal, run their own Workflows and inspect them. The presenter owns server startup, shutdown, persistence and Namespace administration. Default Web UI base URL is `http://localhost:8233`.

**OpenAI Agents SDK integration.** Install and pin the official `temporalio-openai-agents` package with compatible Temporal and OpenAI Agents SDK versions. Configure `OpenAIAgentsPlugin` on the Temporal client used to construct the Worker and on the application's Temporal client. Inside the case Workflow, create an `agents.Agent` and call `await Runner.run(...)`. The plugin executes each model call as a Temporal Activity. Expose the three inventory Activities using `temporalio.openai_agents.workflow.activity_as_tool`, set tool Activity timeouts and retry options, and register the Activity functions with the Worker. Keep the approval Signal and the order-submission Activity under Workflow control. Use recorded tool results for numeric eligibility decisions.
- **Presenter screen.** Identify the operator as the Acme Telco Business service representative and the two branches as customer sites. Put the request, actual execution mode, progress, site evidence, eligible sites, decision controls, receipt and Temporal Web UI link on one page. Show tool names and returned business data. Keep the same case address across refreshes. Show pending, rejected, blocked, completed and error outcomes distinctly. Use the canonical demo styling specified below and fictional telecom data.
- **Workflow.** One Workflow per case. Execute model and service calls as Activities. Persist enough state to recover the accepted request, evidence, proposal and decision. Use stable case IDs and a submission token so a retried browser request finds the same case. Set explicit Activity timeouts and bounded retry policies. Have one layer own retries per external call. Make permanent input errors distinguishable from transient failures.
- **Lookup retries.** Make one HTTP request per Activity attempt. Disable HTTP client retries and turn a 503 into a retryable Activity failure. Give inventory reads their own Temporal Retry Policy with six maximum attempts including the initial attempt, an initial delay of 3 seconds, a backoff coefficient of 2 and a maximum delay of 10 seconds. Expected delays while the Worker is available are approximately 3, 6, 10 and 10 seconds. Use an explicit per-attempt timeout and an overall budget sufficient for the configured retries. Keep permanent input errors non-retryable. Attach the case ID, Activity ID and SDK attempt number to the request and log the actual HTTP outcome with a timestamp. The presenter sees failures as they happen, before the Activity completes.
- **Agent crash at approval.** The sole scripted crash point is the durable human approval wait, once the Workflow has published its complete proposal. Run the agent Workflow and Activities in one independently restartable local Worker process. Send SIGKILL to its verified process ID, confirm it is down and leave it down until the presenter restarts it. Keep the web app and telecom API available. Use the visible approval state as the cue in both the runbook and automation. All retry demonstrations run with the Worker online throughout.
- **Offline approval.** Send a Signal. A successful send means Temporal accepted the message. Only show the decision as processed after the Workflow handles it. A Workflow Query needs a responding Worker, so the browser's offline path must work independently of Queries. One simple implementation is a cases table holding the last published state plus a receipt for a successfully sent Signal. Make repeated sends safe across a failure between sending the Signal and saving the receipt. Ignore stale projections and verify that reloading the page while the Worker is stopped still works.
- **Order service.** Expose an actual local HTTP order endpoint in a process separate from the Worker. Commit the order before returning the injected error. Enforce a database uniqueness constraint on a stable case/site/proposal key across retries and Worker restarts. A repeated key with identical contents returns the original receipt. Conflicting contents for that key return an error. Use a transaction that keeps the order and first-attempt fault state consistent.
- **Storage.** Persist app-owned SQLite data under a configurable project data directory. Use separate locations for demo and tests. Business data and case references survive normal app stops. The same running Temporal Service retains its execution history while the app is stopped.
- **Visibility.** Record case ID, Activity attempt, order key, outcome and receipt for the submission attempts. Count actual model and inventory invocations so the recovery test can compare counts before and after restart. Show execution history in Temporal Web UI. Show individual inventory and order attempts in the browser from the downstream service logs. For each lookup attempt, show the observed HTTP response and its Temporal Activity attempt number. Keep timestamps and identifiers tied to observed events.
- **OpenAI configuration.** In live mode the Worker reads `OPENAI_API_KEY` from its environment and calls OpenAI. Let `OPENAI_MODEL` override a documented, tested OpenAI model that supports tool calls. Resolve runtime configuration outside Workflow code and make model selection stable for an open case. Supply a placeholder-only `.env.example`. Keep credentials out of the browser, Workflow inputs, history, logs and reports. Record the actual model ID and installed integration versions in the live verification report.

## Canonical demo UI

Use the frontend of `temporal-sa/canonical-ai-demo` at commit `5c81ec37c96767a885901d7a08bc3467b485fadb` as the visual reference. Start from its actual layout and CSS. The styles are embedded in [web/index.html](https://github.com/temporal-sa/canonical-ai-demo/blob/5c81ec37c96767a885901d7a08bc3467b485fadb/web/index.html). The [web/app.js renderers](https://github.com/temporal-sa/canonical-ai-demo/blob/5c81ec37c96767a885901d7a08bc3467b485fadb/web/app.js) show how the transcript, progress, approval and side panel behave. Scope reuse to the presentation layer. Connect the adapted UI to this brief’s Python app, OpenAI Agents SDK Workflow and existing local scripts.

| Canonical UI | Telecom adaptation |
| --- | --- |
| Centered chat, Temporal mark, linked execution ID and bottom composer | Title the screen “Branch upgrade agent”. Prefill the representative’s editable St. Louis and Tulsa request. Link the case to its Temporal execution. Keep the right-aligned user message and left-aligned agent response. |
| Persistent 300 px itinerary sidebar | Use a “Branch summary” sidebar. Show each requested site’s current speed, requested speed, circuit and router limits, and outcome as evidence arrives. At 900 px and below, the reference hides its sidebar. Keep the same facts accessible in the conversation. |
| Inline progress card | Show the active lookup and its actual attempts. Let the presenter expand the five St. Louis HTTP results. Use the reference’s compact status rows and preserve their state across refresh and Worker restart. |
| Inline approval card | Show the existing service, old and new speeds and eligible sites beside Approve and Reject. After a successful Signal send, display “Approval received by Temporal” across refresh with the order count at zero while the Worker is offline. Display the order receipt when the telecom API actually issues it. |
| Top-right new-session and Demo controls buttons, right-side drawer | Rename new session to “New case”. Use the drawer for per-case fault choices, mode and Worker status. Show the crash command when the case is awaiting approval, and show the restart command when the Worker is offline. |

Carry over the dark page (`#0c0c10`), panel surfaces (`#16161d`), purple accent (`#8257e8`), Inter/system font stack, subtle borders, pill buttons and 760 px maximum transcript width. Reuse the source’s responsive and reduced-motion rules. Use telecom wording throughout the operator-facing screen.

## Commands Codex must deliver

Use executable shell scripts in `scripts/`, callable from any working directory. Document the supported Python version and provide a one-time setup script that installs locked dependencies in a project-local virtual environment and provisions the browser test dependency. Bind local services to loopback by default. Each background process needs its own log and a recorded process identity. Verify ownership before signaling it, handle stale process IDs and occupied ports, and make repeated starts and stops safe. Use bounded readiness checks. A failed app start should report the specific dependency or component and clean up only processes started by that invocation.

| Command | Contract |
| --- | --- |
| `./scripts/setup.sh` | Prepare the local Python and browser-test environment. |
| `./scripts/start.sh` or `./scripts/start.sh --live` | Use live OpenAI. Check the configured Temporal endpoint, Namespace and required model configuration, seed missing fixtures and start the telecom API, Worker and web app. Wait for application readiness and print the app and Temporal UI URLs. An unreachable Temporal Service produces a clear address-specific error and nonzero exit. |
| `./scripts/start.sh --rehearsal` | Start the same three app processes with the scripted model provider. A repeated start in the same mode preserves cases. Report a mode mismatch if the running Worker uses a different provider. Persist the selected mode for Worker restarts. |
| `./scripts/stop.sh` | Stop all three app processes gracefully. Preserve app state. |
| `./scripts/web-start.sh` and `./scripts/web-stop.sh` | Independently start or stop the presenter web app. |
| `./scripts/telecom-api-start.sh` and `./scripts/telecom-api-stop.sh` | Independently start or stop the fictional telecom API that serves inventory and orders. |
| `./scripts/worker-start.sh` and `./scripts/worker-stop.sh` | Independently start or gracefully stop the agent Worker. Startup after a crash must use the same configuration, provider and task queue. |
| `./scripts/worker-crash.sh` | Use at the Awaiting approval screen. Send SIGKILL to the verified agent Worker, confirm it is down and print the restart command. The open case URL and both attempt logs remain accessible. |
| `./scripts/status.sh` | Show app process state, URLs, Temporal connectivity, configured mode, Worker availability and active case IDs. It must also work with the Worker down. |
| `./scripts/test.sh` | Run unit, integration, browser and recovery tests. Integration and browser tests use the presenter-supplied Temporal endpoint, a unique task queue and Workflow ID prefix, separate local ports and app data per invocation. Stop only the test app processes on exit. Return nonzero on failure. |
| `./scripts/test.sh --live` | Also run end-to-end tests using the real OpenAI API. Report a missing key, unavailable model or provider error explicitly. A live test must exercise at least one real model-selected inventory tool. |
| `./scripts/reset.sh --yes` | With the app stopped and no open demo cases, clear and reseed this demo's business data. Refuse if active demo cases or service state cannot be checked. Keep Temporal history intact. Without the flag, explain the effect and exit. |

## Acceptance tests

Run the integration and browser tests against the already-running Temporal Service and real app Worker processes. Use a browser automation tool such as Playwright. Poll for business states with deadlines. Drive the same HTTP endpoints and controls as the presenter. Tests must check persisted orders as well as text on screen.

| ID | Exercise | Required evidence |
| --- | --- | --- |
| A1 | Start from a clean checkout in rehearsal mode. Submit the featured request. | Both cards show 50 Mbps subscribed, requested speed and exact circuit/router limits. St. Louis proposal shows 50 to 1,000 Mbps on its existing service. Only St. Louis is eligible. Zero orders before approval. |
| A2 | Wait for the approval card after all lookups finish. Hard-kill the Worker with the presenter's script, confirm it is offline, approve in the browser, then refresh before restarting it. | Verify the refreshed page shows Temporal received the decision. The telecom API records zero submission attempts and zero orders while the Worker is down. After restart, verify the same Workflow ID and Run ID, one applied decision, unchanged completed model and lookup call counts, one St. Louis order and zero Tulsa orders. |
| A3 | Enable only lost-response injection in a fresh case. Keep the Worker up through approval and submission. | First attempt committed then returned an error. Second used the same key and receipt. Database count for this case: St. Louis 1, Tulsa 0. With injection off the happy path takes one successful submission. |
| A4 | Double-click submit and approve. Deliver duplicate and conflicting decisions to an open case. | One case for the original submit token. Only the first valid proposal decision is applied. Zero duplicate orders. |
| A5 | Reject the featured proposal. Separately request Tulsa at 1 Gbps and St. Louis at 2 Gbps. | Rejected case has zero orders. Both single-site requests are blocked with the correct limiting component, zero orders and no approval prompt. |
| A6 | Request Tulsa only at 100 Mbps. Test missing speed, an unknown site and missing inventory. | Tulsa qualifies at the exact router limit and only Tulsa is queried. Ambiguous or incomplete requests cannot submit an order. |
| A7 | Force a transient model failure, a permanently unavailable lookup, and invalid/repeated model tool choices. | Transient failure recovers within the configured budget. Exhausted cases stop with a visible reason and zero orders. |
| A8 | Stop all three app processes while waiting for approval. Verify Temporal is still reachable. Restart the app. Run the test suite while a presenter case exists. | Approval still works after restart. Test runs leave the presenter's case intact. Independently start and stop each app component. Check repeated starts/stops, stale process IDs, scoped reset and retained Temporal history. Point startup at an unused port and verify a clear connection failure with no service launched there. |
| A9 | Run live mode on the main request and a paraphrase of the Tulsa-only request. | Record the OpenAI model ID, integration version, Workflow and Run IDs, the plugin-generated model Activity and registered inventory tool Activities, tool results and final business outcomes. Assert valid calls and correct outcomes independent of call ordering or exact wording. |
| A10 | Rehearse the full five-minute path in a real browser. | Record elapsed time after setup, actual startup commands, app/UI URLs, correlated run/order IDs and any presenter-visible rough edges. |
| A11 | Request St. Louis at 50 Mbps, then below 50 Mbps in a fresh case. Also test an unavailable current-speed record. | Equal means already subscribed, lower means downgrade, missing means unknown. Each produces zero orders and no approval prompt. |
| A12 | Select both lookup faults with the Worker running. Repeat with faults off and in an independent fresh case. | For each selected lookup, assert four real 503 responses followed by one 200, SDK attempts 1 through 5 with the same Activity ID, eventual correct evidence, and no extra model decision to retry. Each fault-off lookup succeeds on its first request. Counters are isolated by case and tool. |
| A13 | Compare browser captures of the telecom UI to the pinned canonical frontend at a desktop width and a narrow width. Exercise the opening prompt, retry log, approval, receipt and controls drawer. | Include screenshots in the verification report. At desktop width verify the sidebar, centered chat, message styles, bottom composer and drawer against the source. At narrow width verify that the branch evidence, retry rows and approval controls remain accessible without horizontal scrolling. |

## Build order and handoff

1. Implement the rehearsal path through the browser, OpenAI Agents SDK runner and Temporal plugin. Prove the alternate-speed case before spending time on styling.
2. Test lookup retries with the Worker running, crash recovery at the human approval wait, and lost-response order retries in their own case. Insist on database evidence for the single-order claim.
3. Configure the live OpenAI provider on the same integration. Run both live prompts. Fix failures and rerun the affected tests.
4. Start from an empty app data directory and execute the exact documented presenter path. Also test a warm restart and a second fresh case.
5. Deliver source, locked dependencies, environment example, executable app lifecycle scripts, automated tests, README, a one-page presenter guide and a verification report. Include prerequisites, first-run downloads, measured warm startup time, commands executed, pass/fail/blocked status by acceptance ID, and a sample case ID and order receipt. Mark any untested platform or model explicitly. A passing rehearsal does not establish a passing live demo.

## References for the builder

- [Temporal Python message passing](https://docs.temporal.io/develop/python/workflows/message-passing)
- [Temporal Python error handling](https://docs.temporal.io/develop/python/best-practices/error-handling)
- [Temporal Activity retry policies](https://docs.temporal.io/encyclopedia/retry-policies)
- [Temporal Python Activity timeouts](https://docs.temporal.io/develop/python/activities/timeouts)
- [Temporal Python testing](https://docs.temporal.io/develop/python/best-practices/testing-suite)
- [Temporal OpenAI Agents SDK integration for Python](https://docs.temporal.io/develop/python/integrations/openai-agents)
- [Temporal Python sample with Activity-backed agent tools](https://github.com/temporalio/samples-python/tree/main/openai_agents/basic)
- [OpenAI Agents SDK for Python](https://openai.github.io/openai-agents-python/)
