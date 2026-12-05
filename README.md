# telecom-branch-upgrade-agent

A local durable AI agent demo built on Temporal, the Temporal Python SDK and the OpenAI Agents SDK. An Acme Telco Business service representative asks the agent to upgrade two fictional customer branches to 1 Gbps. The agent reads inventory through three tools, proposes the orders that qualify, waits for the representative's approval and submits them. It does this through lookup faults, a Worker crash at the approval wait and a lost order response without creating a duplicate order. All customer data is fictional.

The presenter screen's presentation layer (layout, styles and renderer structure in `app/static`) is adapted from [temporal-sa/canonical-ai-demo](https://github.com/temporal-sa/canonical-ai-demo) at commit `5c81ec37c96767a885901d7a08bc3467b485fadb`. Its gateway, Docker and Compose files are not used.

## What runs

Three native Python processes, all bound to loopback, against a Temporal Service you already run:

| Process | Default URL | Role |
| --- | --- | --- |
| web app | http://127.0.0.1:8800 | Presenter screen. Starts cases and sends the approval Signal. |
| agent Worker | status on http://127.0.0.1:8802/health | Runs the case Workflow, the model Activities and the tool Activities. |
| telecom API | http://127.0.0.1:8801 | Fictional subscription, circuit, router and order endpoints. Records every attempt. |

No Docker and no containers. Each process owns its own log and, where it has one, its own SQLite file under `DATA_DIR`.

## Requirements

- **A running Temporal Service.** The scripts connect to it and never start, stop or reset it. For local use, for example: `temporal server start-dev --db-filename temporal.db`. Defaults are `localhost:7233`, Namespace `default` and Web UI `http://localhost:8233`.
- **Platform.** Tested on macOS on Apple Silicon with Python 3.13. Linux is supported by the scripts (they read process identity through `ps` on both) but has not been tested.
- **Python 3.11 or later.** `temporalio-openai-agents` requires Python 3.11+ and Temporal Python SDK 1.36.0+. `scripts/setup.sh` picks the first of python3.13, python3.12, python3.11, python3.14 or python3 that is 3.11 or newer, or the interpreter named by `PYTHON`.
- **For live mode only:** an OpenAI API key with access to the configured model.

### First-run downloads

`./scripts/setup.sh` needs network access once to download the locked Python packages from PyPI and the Playwright Chromium build used by the browser tests. After that, rehearsal mode and the full test suite run offline except for the connection to your Temporal Service.

## Setup

```sh
./scripts/setup.sh      # or: make setup
cp .env.example .env    # optional; needed for live OpenAI mode
```

Setup creates a project-local `.venv`, installs `requirements.lock` with hash checking and installs Playwright Chromium. Running it again is safe.

## Start

```sh
./scripts/start.sh --rehearsal   # scripted model, no OpenAI key or traffic   (make rehearsal)
./scripts/start.sh               # live OpenAI, needs OPENAI_API_KEY          (make up)
```

Start checks Temporal first and prints the address it tried if it cannot connect. It then starts the telecom API, the Worker and the web app, waits for each to answer, and prints the app and Temporal Web UI URLs. The chosen mode is saved so a Worker restart uses the same provider.

## Commands

| Script | Make target | What it does |
| --- | --- | --- |
| `./scripts/setup.sh` | `make setup` | Create `.venv`, install locked dependencies and Chromium. |
| `./scripts/start.sh [--live\|--rehearsal]` | `make up`, `make rehearsal` | Start all three processes. Live is the default. A repeated start in the same mode keeps cases. A different mode while running is refused as a mode mismatch. |
| `./scripts/stop.sh` | `make down` | Stop all three gracefully. App data is kept. |
| `./scripts/status.sh` | `make status` | Process state, URLs, Temporal connectivity, mode, Worker availability and open cases. Works with the Worker down. |
| `./scripts/worker-start.sh`, `worker-stop.sh` | `make worker-start`, `make worker-stop` | Start or gracefully stop only the agent Worker, in the saved mode. |
| `./scripts/worker-crash.sh` | `make worker-crash` | Use at the Awaiting approval screen. SIGKILL the verified Worker, confirm it is gone and print the restart command. |
| `./scripts/web-start.sh`, `web-stop.sh` | | Start or stop only the web app. |
| `./scripts/telecom-api-start.sh`, `telecom-api-stop.sh` | | Start or stop only the telecom API. |
| `./scripts/test.sh [--live] [pytest args]` | `make test` | Run the tests in isolation from any running demo. |
| `./scripts/reset.sh [--yes]` | `make reset ARGS=--yes` | Explain, or with `--yes` clear and reseed this demo's business data. |
| `./scripts/check-style.sh` | | Fail on dashes, emoji or locally denylisted names in shipped files. |

Every script works from any directory. Process IDs are recorded with their start time and command line and are checked before any signal, so a stale or recycled PID is never touched.

## Configuration

Set these in the environment or in `.env`. The environment wins.

| Variable | Default | Notes |
| --- | --- | --- |
| `TEMPORAL_ADDRESS` | `localhost:7233` | |
| `TEMPORAL_NAMESPACE` | `default` | |
| `TEMPORAL_UI_BASE_URL` | `http://localhost:8233` | Used for the case link on screen. |
| `BIND_HOST` | `127.0.0.1` | |
| `DATA_DIR` | `data/demo` | SQLite files, logs, PID files and the saved mode. |
| `WEB_PORT` | `8800` | |
| `TELECOM_API_PORT` | `8801` | |
| `WORKER_STATUS_PORT` | `8802` | |
| `TASK_QUEUE` | `branch-upgrade` | |
| `WORKFLOW_ID_PREFIX` | `case-` | |
| `OPENAI_API_KEY` | none | Passed to the Worker only. The web app and telecom API never receive it. |
| `OPENAI_MODEL` | `gpt-6-luna` | Live mode model. Must support tool calls and structured outputs. |

## Model

Rehearsal mode uses a deterministic scripted model (`scripted-rehearsal`) plugged in at the model-call boundary of the same OpenAI Agents SDK runner and Temporal plugin. It makes real tool calls through the same Activities, so the Workflow, retries, approval and orders behave exactly as in live mode.

Live mode uses `OPENAI_MODEL`, default `gpt-6-luna`. OpenAI's model documentation lists it with function calling and structured outputs in the Responses API, and it passed the live acceptance tests (`./scripts/test.sh --live`). `gpt-6.1-terra` also passed and is a reasonable override. `./scripts/start.sh` asks OpenAI whether the key can use the configured model before starting anything, and stops with the specific error if not. The model in use is shown on screen and stored with each case, so an open case keeps its model. The model ID and integration versions of the last live run are recorded in VERIFICATION-REPORT.md. A passing rehearsal does not establish a passing live demo.

## Pinned versions

Direct dependencies are pinned in `requirements.in` and fully locked with hashes in `requirements.lock` (regenerate with `./scripts/lock.sh`, which needs uv).

| Package | Version |
| --- | --- |
| temporalio | 1.37.0 |
| temporalio-openai-agents | 2.0.0 |
| openai-agents | 0.24.0 |
| openai | 3.65.0 |
| fastapi | 0.165.2 |
| uvicorn | 0.55.0 |
| httpx | 0.29.0 |
| pytest | 9.2.0 |
| pytest-asyncio | 1.5.0 |
| playwright | 1.65.3 |

`temporalio-openai-agents` 2.0.0 supports `openai-agents` 0.22 through 0.24, so `openai-agents` is held at 0.24.0 even though newer releases exist. Tested against Temporal server 1.32.2.

## Tests

```sh
./scripts/test.sh                 # unit, integration, end-to-end, browser and recovery tests
./scripts/test.sh tests/e2e -k a05   # a selection
./scripts/test.sh --live          # also the live OpenAI tests (needs OPENAI_API_KEY)
```

Each run uses its own data directory, ports, task queue and Workflow ID prefix, stops only the processes it started and leaves a presenter's open case alone. Acceptance tests are named `test_aNN_<slug>`, so `-k test_a01_` selects one.

## Finding your way

Run `git ls-files` to list the source. CONTRACT.md fixes the Workflow, Signal, Query and payload names. RUNBOOK.md walks the presenter path and points to the code behind each beat. TALK_TRACK.md is the spoken presenter guide.
