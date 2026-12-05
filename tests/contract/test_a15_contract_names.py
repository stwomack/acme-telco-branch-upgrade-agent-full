"""A15: CONTRACT.md names and keys exist in the worker constants; the web app
imports nothing from the worker package and uses the same strings."""

from __future__ import annotations

import ast
import re

from shared.config import PROJECT_ROOT
from worker import contract

CONTRACT = (PROJECT_ROOT / "CONTRACT.md").read_text()


def section(title: str) -> str:
    m = re.search(rf"^## {re.escape(title)}\n(.*?)(?=^## |\Z)", CONTRACT, re.S | re.M)
    assert m, f"CONTRACT.md has no section {title!r}"
    return m.group(1)


def first_column_keys(text: str) -> list[str]:
    keys = []
    for line in text.splitlines():
        m = re.match(r"^\|\s*`([a-z_]+)`\s*\|", line)
        if m:
            keys.append(m.group(1))
    return keys


def test_a15_names_match_worker_constants():
    names = section("Names")
    assert f"`{contract.WORKFLOW_TYPE}`" in names
    assert f"`{contract.SIGNAL_SUBMIT_DECISION}`" in names
    assert f"`{contract.QUERY_CASE_STATE}`" in names
    assert "Task queue" in names


def test_a15_payload_keys_exist_in_constants():
    assert set(first_column_keys(section("Workflow input"))) == set(contract.INPUT_KEYS)
    assert set(first_column_keys(section(f"Signal `{contract.SIGNAL_SUBMIT_DECISION}`"))) == set(contract.DECISION_KEYS)
    assert set(first_column_keys(section("Published case state"))) == set(contract.STATE_KEYS)


def test_a15_keys_are_snake_case():
    for key in (*contract.INPUT_KEYS, *contract.DECISION_KEYS, *contract.STATE_KEYS):
        assert re.fullmatch(r"[a-z]+(_[a-z]+)*", key), key


def test_a15_statuses_documented():
    status_row = next(line for line in section("Published case state").splitlines() if line.startswith("| `status`"))
    for name in dir(contract):
        if name.startswith("STATUS_"):
            assert f"`{getattr(contract, name)}`" in status_row, name


def test_a15_tool_behavior_table():
    tools = section("Tool behavior")
    for tool in ("get_current_service_speed", "get_circuit_capacity", "get_router_capacity", "submit_order"):
        assert tool in tools
    assert "activity_as_tool" in tools and "submit_decision" in tools


def test_a15_web_app_imports_nothing_from_worker():
    offenders = []
    for path in (PROJECT_ROOT / "app").rglob("*.py"):
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                offenders += [f"{path}: {a.name}" for a in node.names if a.name == "worker" or a.name.startswith("worker.")]
            elif isinstance(node, ast.ImportFrom) and node.module and (node.module == "worker" or node.module.startswith("worker.")):
                offenders.append(f"{path}: from {node.module}")
    assert offenders == []


def test_a15_web_app_uses_contract_strings():
    source = "\n".join(p.read_text() for p in (PROJECT_ROOT / "app").rglob("*.py"))
    assert f'"{contract.WORKFLOW_TYPE}"' in source
    assert f'"{contract.SIGNAL_SUBMIT_DECISION}"' in source
    for key in contract.INPUT_KEYS:
        assert f'"{key}"' in source, key
    for key in contract.DECISION_KEYS:
        assert f'"{key}"' in source, key
