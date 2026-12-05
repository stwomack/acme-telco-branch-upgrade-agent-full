# Changes to BUILD-BRIEF.md

These amendments override BUILD-BRIEF.md where they conflict. BUILD-BRIEF.md is the unmodified original, so its section headings are stable and the briefRefs in prd.json match them. Wherever the brief addresses Codex, it means the builder, which is Claude Code running story by story from prd.json.

## 1. Temporal and integration facts checked against the docs

Re-verify each against the versions you pin, and prefer the installed package over this list if they disagree.

- Maximum attempts counts the first attempt. With six attempts, initial interval 3 seconds, coefficient 2 and maximum interval 10 seconds, the delays between attempts are 3, 6, 10, 10 and 10 seconds. With four faults per lookup, attempts 1 to 4 fail, the delays are 3, 6, 10 and 10 seconds, and attempt 5 succeeds. The sixth attempt is spare. Do not change these numbers.
- activity.info().attempt starts at 1 and increases on each retry. The Activity ID is stable across retries. These facts apply to tool Activities as well.
- Individual attempts of a retrying Activity are not written to workflow history. The Web UI shows the pending Activity with its attempt count and last failure. The per-attempt rows in the browser come from the telecom API attempt log, as the brief specifies. Do not try to rebuild them from history.
- Sending a Signal returns when the server accepts it and records WorkflowExecutionSignaled in history. It does not need a Worker. A Query needs a polling Worker. A Signal cannot return an error to the sender, so duplicate and conflicting decisions are resolved inside the Workflow by proposal ID.
- Only start-to-close and heartbeat timeouts are retried. Set start-to-close explicitly on every Activity. Non-retryable failures use ApplicationError with non_retryable set, or a non-retryable error type, which matches on exact type name and not on message text.
- The integration is the standalone package temporalio-openai-agents. OpenAIAgentsPlugin and ModelActivityParameters import from temporalio.openai_agents. activity_as_tool imports from temporalio.openai_agents.workflow. The older temporalio.contrib.openai_agents path is a compatibility route, so do not use it in new code. The package requires Python 3.11 or later and Temporal Python SDK 1.36.0 or later. Version 2.0.0 and later contain breaking changes, so read the release notes for the version you pin.
- Register OpenAIAgentsPlugin on the Client. A Worker built from that Client picks the plugin up. Attach a plugin to the web app's Client as well so payloads convert the same way. A custom model provider goes to the Worker's plugin through the model_provider argument. The starting Client needs the plugin but no provider.
- ModelActivityParameters defaults to a 60 second start-to-close timeout and a 10 second heartbeat timeout. It also accepts schedule_to_close_timeout and retry_policy. Set both timeouts and a bounded retry policy explicitly.
- The integration docs show activity_as_tool with start_to_close_timeout only and do not list a retry policy option. Read the installed function signature before relying on one. If it does not accept a Retry Policy, a function tool that awaits workflow.execute_activity with the policy is the likely fallback, because function tools run in the Workflow. Confirm that against the docs and a test before adopting it, and record the decision in progress.txt.
- An Activity-backed tool receives a copy of the agent context and cannot change it. Collect evidence from the recorded tool results of the run, not from shared state.
- Check what Runner.run does when a tool Activity exhausts its retries, whether it raises or hands an error to the model. The Workflow must record the exhausted lookup and finish with a visible reason and zero orders however the model reacts.
- OpenAI Agents SDK tracing is documented as on by default, with OPENAI_AGENTS_DISABLE_TRACING=1, set_tracing_disabled(True) and RunConfig.tracing_disabled as the off switches. Confirm against the pinned version that rehearsal mode attempts no outbound trace export, and test it.
- temporal server start-dev serves the frontend on 7233 and the Web UI on the frontend port plus 1000, which is 8233. State persists across restarts only when started with --db-filename and the same path each time.

## 2. Crash at approval

The only scripted crash point is the approval wait after the Workflow has published its complete proposal. All retry demonstrations keep the Worker running. worker-crash.sh takes no timing options. It confirms the Worker's recorded process identity, sends SIGKILL, verifies the process is gone, and prints the restart command. The cue in the runbook and in automation is the visible Awaiting approval state. Automation waits for that state before it runs the script.

## 3. Conventions from canonical-ai-demo beyond the UI

- A Makefile whose targets call the scripts, listed in CLAUDE.md.
- CONTRACT.md fixing the workflow type name, task queue, Signal and Query names, and payload shapes. Payloads are plain JSON with snake_case keys. The web app drives the Workflow by string names only.
- A tool behavior table in one place: the three inventory tools run as Activities and return results to the model, the approval gate is a durable Signal wait in the Workflow, and order submission is an Activity outside the model's reach.
- RUNBOOK.md covers setup, the beat-by-beat path with the code location of each beat, fault injection and troubleshooting.
- TALK_TRACK.md is the presenter guide the brief asks for. Each beat is Tell, Show, Tell, with spoken lines in quotes. Include an overview, three takeaways, a Q and A section, stall guidance and a reset section. Cover the main path, the separate order-retry demonstration and the alternate requests. It addresses the room generically and quotes no one. Keep the beats terse.

## 4. Storage and counters

The web app owns the cases projection and Signal receipts. The telecom API owns inventory counters, inventory attempt logs, orders and order attempts. The Worker owns no SQLite file unless a counter needs one. Temporal owns its own state. Recovery tests compare completed model and inventory call counts before and after a Worker restart, so those counts must come from places that survive the Worker's death: the telecom API attempt log for inventory calls, and either workflow history or a file under the data directory for model calls. Never keep them only in Worker memory. Demo and tests use different data directories and different ports.

## 5. Model modes and providers

The two modes are Live OpenAI, the default, and Scripted rehearsal. Both run the same Workflow, the same Agent, the same Activity-backed tools and the same approval and order paths. Rehearsal substitutes a deterministic model provider passed to the Worker's plugin through model_provider. Look at temporalio.openai_agents.testing in the installed package first and reuse what it offers. The scripted provider produces the tool calls and final messages itself, with tracing disabled and no key.

The web app resolves the model name outside Workflow code and passes it in the Workflow input, so an open case keeps its model. Choose the live default model by checking the OpenAI documentation for a model that supports tool calls and testing it. Record the pinned model in README.md and the report. The mode is persisted in the data directory so a Worker restart after a crash uses the same provider and task queue. A restart in a different mode reports a mismatch instead of switching.

## 6. Process management and scripts

- Each background process writes its own log under the data directory and records its process identity, meaning the PID together with a value such as its start time or command line. Verify identity before signaling, and handle stale PID files and occupied ports.
- Bind to loopback. Use bounded readiness checks. A failed start names the failing dependency or component and cleans up only the processes that invocation started.
- start.sh checks the Temporal endpoint and Namespace first. When Temporal is unreachable it prints the address it tried and exits nonzero. No script ever launches a Temporal process.
- start.sh removes OPENAI_API_KEY from the environment of the web app and telecom API processes. Only the Worker receives it.
- The drawer's Worker status must not rely on Workflow Queries, because a Query needs a polling Worker. Pick a status source from the docs, such as task queue poller information or a Worker heartbeat file, and verify it behaves when the Worker is down.
- reset.sh refuses when the app is running, when open demo cases exist, or when it cannot check either. It clears and reseeds business data only and leaves Temporal history alone. With no flag it explains and changes nothing.
- test.sh uses a unique task queue and Workflow ID prefix, separate ports and a separate data directory per run, stops only its own processes, and leaves a presenter's running case untouched.

## 7. Canonical UI source

Clone temporal-sa/canonical-ai-demo into a scratch directory outside the repository and check out the pinned commit. Confirm the commit exists and that web/index.html and web/app.js are present at it. If either check fails, write BLOCKED with the exact output. The repository page could not be read by automated tools when this package was prepared, so the commit is unconfirmed. No license file was visible at the repository root. Adapt the presentation layer only, which is the HTML, the CSS and the renderer functions. Add a source attribution line with the repository and commit to README.md. Do not commit the clone.

For A13, render the reference at the pinned commit if it can be shown without its backend and compare screenshots. If it cannot, compare against the CSS values in its source and say in the report that the comparison was against source values.

## 8. Audience hygiene

The audience paragraph in the brief, including what individuals said publicly, is unverified. Names and attributed statements stay out of every shipped file listed in CLAUDE.md. The presenter table in the brief names a person in its column header, so shipped copy says the audience. Do not fetch the LinkedIn reference link in the brief. Nothing in the build depends on it.

## 9. Added acceptance tests

- A14: each Makefile target runs the matching script and returns its exit code.
- A15: every Signal name, Query name and payload key in CONTRACT.md exists in the worker constants, and the web app package imports nothing from the worker package.

The brief's A1 to A13 keep their numbers. The report covers A1 to A15.

## 10. Staging

Follow the priority order in prd.json. The core path is S01 to S10: scaffold, telecom API, decision engine, agent and rehearsal provider, Workflow, approval, web app, lifecycle scripts and presenter UI. S11 to S18 follow in order once the core path passes: crash at approval, end-to-end outcomes, isolated test runner and reset, documentation, rehearsal, UI comparison, live OpenAI and the report. S17 needs OPENAI_API_KEY in the environment. Without it, write BLOCKED for S17 and continue. S18 does not depend on S17, so the report records A9 as blocked or untested.
