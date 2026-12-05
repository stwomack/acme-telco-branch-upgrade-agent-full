"""scripts/check-style.sh: exit codes, what it scans and what it never scans.

Offending characters are built with chr() so this file stays clean itself."""

from __future__ import annotations

import shutil
import subprocess

import pytest

from shared.config import PROJECT_ROOT

EM, EN, ROCKET, CHECK = chr(0x2014), chr(0x2013), chr(0x1F680), chr(0x2705)
REQUIRED_FILES = ["README.md", "RUNBOOK.md", "TALK_TRACK.md", "CONTRACT.md", "Makefile"]
REQUIRED_DIRS = ["app", "worker", "services", "shared", "tests"]


@pytest.fixture
def tree(tmp_path):
    (tmp_path / "scripts").mkdir()
    shutil.copy(PROJECT_ROOT / "scripts" / "check-style.sh", tmp_path / "scripts" / "check-style.sh")
    for f in REQUIRED_FILES:
        (tmp_path / f).write_text("clean text\n")
    for d in REQUIRED_DIRS:
        (tmp_path / d).mkdir()
        (tmp_path / d / "x.py").write_text("x = 1\n")
    return tmp_path


def run(root):
    return subprocess.run([str(root / "scripts" / "check-style.sh")], capture_output=True, text=True)


def test_clean_tree_passes(tree):
    r = run(tree)
    assert r.returncode == 0 and "clean" in r.stdout


@pytest.mark.parametrize("bad", [EM, EN, ROCKET, CHECK, "&" + "mdash;", "&#" + "8211;"])
def test_dash_or_emoji_fails_with_file_and_line(tree, bad):
    (tree / "worker" / "deep").mkdir()
    (tree / "worker" / "deep" / "y.py").write_text(f"ok\nbad {bad} here\n")
    r = run(tree)
    assert r.returncode == 1
    assert "worker/deep/y.py:2:" in r.stdout


def test_missing_required_path_exits_2(tree):
    (tree / "TALK_TRACK.md").unlink()
    r = run(tree)
    assert r.returncode == 2 and "TALK_TRACK.md" in r.stderr


def test_verification_report_scanned_when_present(tree):
    (tree / "VERIFICATION-REPORT.md").write_text(f"a {EM} b\n")
    assert "VERIFICATION-REPORT.md:1:" in run(tree).stdout


def test_builder_inputs_never_scanned(tree):
    for name in ("BUILD-BRIEF.md", "BRIEF-CHANGES.md", "CLAUDE.md", "PROMPT.md", "prd.json", "progress.txt"):
        (tree / name).write_text(f"a {EM} b {ROCKET}\n")
    assert run(tree).returncode == 0


def test_denylist_names_fail_without_echoing_them(tree):
    (tree / ".style-denylist").write_text("# comment\n\nZelda Quux\n")
    (tree / "RUNBOOK.md").write_text("fine\nAsk zelda quux about it\n")
    r = run(tree)
    assert r.returncode == 1 and "RUNBOOK.md:2: name from .style-denylist (entry 1)" in r.stdout
    assert "Zelda" not in r.stdout + r.stderr


def test_binary_files_skipped(tree):
    (tree / "app" / "logo.png").write_bytes(b"\x89PNG\x00\x00" + EM.encode())
    assert run(tree).returncode == 0


def test_real_repository_is_clean():
    r = subprocess.run([str(PROJECT_ROOT / "scripts" / "check-style.sh")], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_denylist_is_gitignored():
    assert ".style-denylist" in (PROJECT_ROOT / ".gitignore").read_text().splitlines()
