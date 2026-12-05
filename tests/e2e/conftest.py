"""One rehearsal stack of the three real processes for the end-to-end outcomes,
started through start.sh with test options enabled in the web app and telecom API."""

from __future__ import annotations

import pytest

from tests.browser_support import browser, page, running_stack  # noqa: F401


@pytest.fixture(scope="session")
def stack(tmp_path_factory):
    with running_stack(tmp_path_factory, "e2e", APP_ENABLE_TEST_OPTIONS="1", TELECOM_ENABLE_TEST_SWITCHES="1") as s:
        yield s
