# telecom-branch-upgrade-agent

A local durable AI agent demo built on Temporal, the Temporal Python SDK and the OpenAI Agents SDK. An Acme Telco Business service representative asks the agent to upgrade two fictional customer branches to 1 Gbps. All customer data is fictional.

The presenter screen's presentation layer (layout, styles and renderer structure in `app/static`) is adapted from [temporal-sa/canonical-ai-demo](https://github.com/temporal-sa/canonical-ai-demo) at commit `5c81ec37c96767a885901d7a08bc3467b485fadb`. Its gateway, Docker and Compose files are not used.

## Requirements

- macOS or Linux. Tested on macOS (Apple Silicon) with Python 3.13.
- Python 3.11 or later. `temporalio-openai-agents` requires Python 3.11+ and Temporal Python SDK 1.36.0+. `scripts/setup.sh` picks the first of python3.13, python3.12, python3.11, python3.14 or python3 that is 3.11 or newer, or the interpreter named by `PYTHON`.
- A Temporal Service that you run yourself, for example `temporal server start-dev --db-filename temporal.db`. The scripts connect to it and never start, stop or reset it.
- Network access on first setup for PyPI and the Playwright Chromium download.

## Setup

```sh
./scripts/setup.sh      # or: make setup
cp .env.example .env    # optional, for live OpenAI mode
```

Setup creates a project-local `.venv`, installs `requirements.lock` with hash checking and installs Playwright Chromium. Running it again is safe.

## Configuration

| Variable | Default |
| --- | --- |
| `TEMPORAL_ADDRESS` | `localhost:7233` |
| `TEMPORAL_NAMESPACE` | `default` |
| `TEMPORAL_UI_BASE_URL` | `http://localhost:8233` |
| `BIND_HOST` | `127.0.0.1` |
| `DATA_DIR` | `data/demo` |
| `WEB_PORT` | `8800` |
| `TELECOM_API_PORT` | `8801` |
| `WORKER_STATUS_PORT` | `8802` |
| `OPENAI_API_KEY` | none, Worker only |
| `OPENAI_MODEL` | see live mode |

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

`temporalio-openai-agents` 2.0.0 supports `openai-agents` 0.22 through 0.24, so `openai-agents` is held at 0.24.0 even though newer releases exist.

## Tests

```sh
.venv/bin/pytest tests/unit -q
```
