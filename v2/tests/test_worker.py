from __future__ import annotations

from bandi.worker import runtime
from bandi.worker.reason import outcome_for_reason
from bandi.worker.scenario import default_scenario
from bandi.dispatch.models import from_text


def test_completed_turn_end():
    scenario = {"steps": [
        {"type": "log", "level": "warn", "message": "正常告警也走 stderr"},
        {"type": "turn_end", "reason": {"kind": "completed"}},
    ]}
    result = runtime.run_scenario(scenario)
    assert result.reason_kind == "completed"
    assert result.outcome == "succeeded"
    assert result.known_reason is True
    assert "正常告警" in result.stderr_tail


def test_stderr_noise_does_not_fail_success():
    scenario = {"steps": [
        {"type": "log", "level": "error", "message": "warning: something noisy"},
        {"type": "turn_end", "reason": {"kind": "completed"}},
    ]}
    result = runtime.run_scenario(scenario)
    assert result.outcome == "succeeded"


def test_exit_zero_but_abandoned_is_failed():
    result = runtime.run_scenario({"steps": [{"type": "turn_end", "reason": {"kind": "max_turns"}}]})
    assert result.returncode == 0
    assert result.outcome == "failed"


def test_crash_without_turn_end_is_failed():
    result = runtime.run_scenario({"steps": [{"type": "crash"}]})
    assert result.reason_kind == "missing_turn_end"
    assert result.outcome == "failed"


def test_unknown_reason_is_failed_and_flagged():
    outcome, known = outcome_for_reason("weird_kind")
    assert outcome == "failed"
    assert known is False


def test_fault_injection_after_tool():
    scenario = {"steps": [
        {"type": "tool", "tool": "fs.read", "args": {"path": "x"}},
        {"type": "turn_end", "reason": {"kind": "completed"}},
    ]}
    result = runtime.run_scenario(scenario, fault_after_tool=True)
    assert result.outcome == "failed"
    assert result.reason_kind == "missing_turn_end"


def test_default_scenario_adds_dangerous_tool():
    safe = default_scenario(from_text("修复登录页"))
    dangerous = default_scenario(from_text("删掉旧日志"))
    assert [step.get("tool") for step in safe["steps"] if step["type"] == "tool"] == ["fs.read", "fs.write"]
    assert "fs.delete" in [step.get("tool") for step in dangerous["steps"] if step["type"] == "tool"]
