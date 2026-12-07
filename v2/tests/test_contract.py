from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from bandi.contract import compute_freeze, load_contract, verify_freeze
from bandi.errors import ContractError


def test_contract_versions_and_counts(contract):
    assert contract.version == "v0.5.1"
    assert len(contract.states) == 9
    assert len(contract.transitions) == 12
    assert len(contract.forbidden) == 1


def test_legal_transition(contract):
    assert contract.transition("created", "running") == {"allowed": True, "reason": "ok"}


def test_forbidden_transition(contract):
    assert contract.transition("outcome_unknown", "running")["reason"] == "forbidden"


def test_illegal_transition(contract):
    assert contract.transition("succeeded", "running")["reason"] == "illegal"


def test_unknown_state(contract):
    assert contract.transition("nope", "running")["reason"] == "unknown_state"


def test_pep_decisions(contract):
    assert contract.pep(2, "fs.write")["decision"] == "allowed"
    assert contract.pep(2, "fs.delete")["decision"] == "approval_required"
    assert contract.pep(0, "shell.exec")["reason"] == "capability_tier"
    assert contract.pep(3, "nope")["reason"] == "unknown_tool"


def test_allowed_tools_exclude_dangerous(contract):
    tools = contract.allowed_tools(2)
    assert "fs.read" in tools
    assert "fs.write" in tools
    assert "fs.delete" not in tools


def test_freeze_verifies(contract):
    assert verify_freeze(contract.root) == []


def test_freeze_detects_drift(tmp_path, contract):
    copied = tmp_path / "contract"
    shutil.copytree(contract.root, copied)
    target = copied / "tools.json"
    target.write_text(target.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    assert "tools.json" in verify_freeze(copied)


def test_compute_freeze_covers_fixtures(contract):
    freeze = compute_freeze(contract.root)
    assert any(name.startswith("fixtures/") for name in freeze)
    assert "status-transitions.json" in freeze
