"""Live OpenAI tests. They run only through ./scripts/test.sh --live (LIVE_TESTS=1),
which refuses to start without OPENAI_API_KEY. The key reaches only the Worker."""

from __future__ import annotations

import os

import pytest

from tests.browser_support import running_stack

# Captured at collection, before any test runs: the in-process web app fixture used
# by other test folders removes OPENAI_API_KEY from this process's environment, as
# the web app does in production.
LIVE_KEY = os.environ.get("OPENAI_API_KEY", "")


def pytest_collection_modifyitems(config, items):
    if os.environ.get("LIVE_TESTS") == "1":
        return
    skip = pytest.mark.skip(reason="live OpenAI tests run only with ./scripts/test.sh --live")
    for item in items:
        if "tests/live/" in str(item.fspath).replace("\\", "/"):
            item.add_marker(skip)


@pytest.fixture(scope="session")
def openai_key() -> str:
    if not LIVE_KEY:
        pytest.fail("LIVE_TESTS=1 but OPENAI_API_KEY is missing: live tests need a key in the environment or .env")
    return LIVE_KEY


@pytest.fixture(scope="module")
def live_stack(tmp_path_factory, openai_key):
    with running_stack(tmp_path_factory, "live", mode="live", OPENAI_API_KEY=openai_key) as s:
        yield s
