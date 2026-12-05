"""A14: each Makefile target runs the matching script and returns its exit code."""

from __future__ import annotations

import subprocess

import pytest

from shared.config import PROJECT_ROOT

TARGETS = {
    "setup": ("setup.sh", []),
    "up": ("start.sh", ["--live"]),
    "rehearsal": ("start.sh", ["--rehearsal"]),
    "down": ("stop.sh", []),
    "status": ("status.sh", []),
    "test": ("test.sh", []),
    "reset": ("reset.sh", []),
    "worker-start": ("worker-start.sh", []),
    "worker-stop": ("worker-stop.sh", []),
    "worker-crash": ("worker-crash.sh", []),
}


@pytest.fixture
def stubs(tmp_path):
    log = tmp_path / "calls.log"
    for script, _ in TARGETS.values():
        stub = tmp_path / script
        stub.write_text(f'#!/usr/bin/env bash\necho "{script} $*" >> "{log}"\nexit "${{STUB_EXIT:-0}}"\n')
        stub.chmod(0o755)
    return tmp_path, log


@pytest.mark.parametrize("target", sorted(TARGETS))
@pytest.mark.parametrize("code", [0, 3])
def test_a14_target_runs_script_and_returns_exit_code(stubs, target, code):
    folder, log = stubs
    r = subprocess.run(["make", "-s", "-C", str(PROJECT_ROOT), target, f"SCRIPTS={folder}"],
                       env={"PATH": "/usr/bin:/bin:/opt/homebrew/bin", "STUB_EXIT": str(code)}, capture_output=True, text=True)
    script, args = TARGETS[target]
    assert log.read_text().split("\n")[0].split() == [script, *args]
    assert (r.returncode == 0) == (code == 0)


def test_a14_reset_passes_args():
    text = (PROJECT_ROOT / "Makefile").read_text()
    assert "$(SCRIPTS)/reset.sh $(ARGS)" in text


def test_a14_default_scripts_folder_is_the_project():
    text = (PROJECT_ROOT / "Makefile").read_text()
    assert "SCRIPTS ?= $(CURDIR)/scripts" in text
    for script, _ in TARGETS.values():
        if script not in ("test.sh", "reset.sh"):  # delivered in S13
            assert (PROJECT_ROOT / "scripts" / script).exists(), script
