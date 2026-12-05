from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

import delivery_gate as gate


def test_parse_task_card_sections(tmp_path):
    card = tmp_path / "TASK.md"
    card.write_text(
        "# 任务\n\n### ALLOW:\n- m1/\n- v2/\n\n### DENY:\n- docs/secret.md\n\n### EXEMPT:\n- README.md\n",
        encoding="utf-8",
    )
    boundary = gate.parse_task_card(card)
    assert boundary.allow == ["m1/", "v2/"]
    assert boundary.deny == ["docs/secret.md"]
    assert boundary.exempt == ["README.md"]


def test_scope_flags_outside_allow():
    boundary = gate.Boundary(allow=["m1/", "v2/"])
    step = gate.scope_step(Path("."), boundary, ["m1/pom.xml", "docs/x.md"])
    assert step.result == "fail"
    assert step.detail["violations"] == ["docs/x.md"]


def test_scope_deny_wins():
    boundary = gate.Boundary(allow=["m1/"], deny=["m1/target/"])
    step = gate.scope_step(Path("."), boundary, ["m1/target/m1.jar"])
    assert step.result == "fail"


def test_scope_exempt_skips():
    boundary = gate.Boundary(allow=["m1/"], exempt=["README.md"])
    step = gate.scope_step(Path("."), boundary, ["README.md"])
    assert step.result == "pass"


def test_scan_secrets_reports_line_number_only():
    text = "line one\npassword = \"supersecret123\"\nline three"
    assert gate.scan_secrets_in_text(text) == [2]
    assert "supersecret123" not in str(gate.scan_secrets_in_text(text))


@pytest.mark.parametrize("secret", [
    "AKIA" + "A" * 16,
    "ghp_" + "b" * 36,
    "sk-" + "c" * 24,
    "-----BEGIN RSA " + "PRIVATE KEY-----",
])
def test_secret_patterns(secret):
    assert gate.scan_secrets_in_text(secret) == [1]


def test_write_atomic(tmp_path):
    target = tmp_path / "nested" / "latest.json"
    gate._write_atomic(target, {"b": 2, "a": 1})
    assert target.read_text(encoding="utf-8").startswith('{\n  "a": 1')
    assert not target.with_suffix(".json.tmp").exists()


def test_docs_step_strict(tmp_path):
    (tmp_path / "README.md").write_text("x", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "01-项目分析与还原说明.md").write_text("x", encoding="utf-8")
    assert gate.docs_step(tmp_path, strict=False).result == "pass"
    assert gate.docs_step(tmp_path, strict=True).result == "fail"
    (tmp_path / ".handoff").mkdir()
    (tmp_path / ".handoff" / "RESULT-0001.md").write_text("x", encoding="utf-8")
    assert gate.docs_step(tmp_path, strict=True).result == "pass"


def _git_repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "verify@example.invalid"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "verify"], cwd=tmp_path, check=True)
    (tmp_path / "README.md").write_text("x", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=tmp_path, check=True)
    return tmp_path


def test_git_head_and_rollback(tmp_path):
    repo = _git_repo(tmp_path)
    head = gate.git_head(repo)
    assert len(head) == 12
    (repo / "docs").mkdir()
    (repo / "docs" / "ROLLBACK.md").write_text("rollback", encoding="utf-8")
    step = gate.rollback_step(repo)
    assert step.result == "pass"
    assert head in step.detail["rollback_cmd"]


def test_contract_step_passes():
    step = gate.contract_step(gate.ROOT)
    assert step.result == "pass"
