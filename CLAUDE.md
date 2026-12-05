# telecom-branch-upgrade-agent

A local, presenter-ready durable AI agent demo built on Temporal with the Python SDK and the OpenAI Agents SDK. Three native Python processes (web app, agent Worker, telecom API) run on macOS or Linux against a Temporal Service that the presenter already runs. A fictional Acme Telco Business service representative asks the agent to upgrade two fictional customer branches to 1 Gbps. The agent gathers evidence through three read-only inventory tools, proposes eligible orders, waits for the representative's approval, and submits through a Worker crash at the approval wait, lookup faults and a lost order response without creating duplicate orders.

## Inputs, in order of precedence

1. BRIEF-CHANGES.md overrides everything below it where they conflict.
2. BUILD-BRIEF.md is the product and acceptance specification.
3. prd.json is the story list. progress.txt is the running log.

## Rules

- Verify Temporal SDK, Temporal CLI and OpenAI Agents integration behavior against the official documentation and the installed package for the versions you pin before writing code that depends on it. Use the Temporal developer skill and the Temporal docs MCP server if they are available. Do not rely on memory for retry, timeout, Signal, persistence or plugin behavior.
- Temporal is presenter-managed. Scripts and tests connect to it and never start, stop, reset or reconfigure it. Defaults are address localhost:7233, Namespace default and Web UI http://localhost:8233, each overridable through environment variables. Tests use a unique task queue and Workflow ID prefix.
- No Docker and no containers. Three native Python processes bound to loopback.
- All I/O happens in Activities and Workflow code stays deterministic. The three inventory tools are Activities exposed with activity_as_tool. Function tools that run inside the Workflow never perform I/O.
- The model chooses tools and explains findings. It has no ordering or approval tool. Eligibility and order contents come from the decision engine in plain code, computed from recorded tool results and never from model prose.
- One layer owns retries per external call. Inventory reads use the Temporal Retry Policy in the brief. HTTP client retries are disabled.
- OPENAI_API_KEY exists only in the Worker's environment. It never reaches the web app process, the browser, Workflow inputs, history, logs or reports. Only .env.example with placeholders is committed.
- The web app and the telecom API each own their SQLite file under a configurable data directory. Demo and tests use different directories. Never share one file across processes. Any counter that a test compares across a Worker restart must survive the Worker's death.
- The web app drives the Workflow by string names and imports nothing from the worker package.
- The UI adapts the presentation layer of temporal-sa/canonical-ai-demo at commit 5c81ec37c96767a885901d7a08bc3467b485fadb. Vanilla JavaScript, no build step. Do not copy its gateway, Docker or Compose files.
- Fictional data only. The phrase "Acme Telco Business service representative" appears as a plain text role label and nothing more. No logos, Acme Telco brand colors or fonts, and no imitation of Acme Telco software. Do not name real people in the UI, README, TALK_TRACK.md, RUNBOOK.md, CONTRACT.md, VERIFICATION-REPORT.md, fixtures, tests or script output.
- BUILD-BRIEF.md, BRIEF-CHANGES.md, CLAUDE.md, PROMPT.md, prd.json and progress.txt are builder inputs. Do not link them from README.md or the UI.
- No emojis anywhere. No em dashes or en dashes in code, documentation, UI copy or script output. scripts/check-style.sh enforces this once it exists.
- Name acceptance tests test_aNN_<slug> with zero-padded numbers, such as test_a01_main_path and test_a15_contract_names. Select one with -k test_a01_ so that A1 never matches A10 to A15.
- Keep .venv, data directories, logs, .env and .style-denylist out of git through .gitignore.
- Done means the verification commands passed in this iteration. Report anything untested or blocked as untested or blocked. A passing rehearsal does not establish a passing live demo.

## Commands

Scripts live in scripts/ and work from any directory. The Python virtual environment is .venv, and tests run through .venv/bin/pytest. The Makefile wraps the scripts with these targets: setup, up, rehearsal, down, status, test, reset, worker-start, worker-stop and worker-crash.

A Temporal Service must already be running before any story from S06 onward can be verified. For local development the presenter starts one, for example with temporal server start-dev and a --db-filename so history survives restarts.
