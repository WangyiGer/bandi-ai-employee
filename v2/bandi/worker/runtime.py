"""worker 运行时：逐行解析 stdout JSONL，只取 turn_end.reason.kind。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .. import config
from .reason import outcome_for_reason

CST = timezone(timedelta(hours=8))


@dataclass
class AgentResult:
    reason_kind: str
    outcome: str
    known_reason: bool
    events: list[dict[str, Any]] = field(default_factory=list)
    stderr_tail: str = ""
    returncode: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "reason_kind": self.reason_kind,
            "outcome": self.outcome,
            "known_reason": self.known_reason,
            "events": self.events,
            "stderr_tail": self.stderr_tail,
            "returncode": self.returncode,
        }


def run_scenario(scenario: dict[str, Any], *, timeout: float = 30.0,
                 fault_after_tool: bool = False) -> AgentResult:
    config.ensure_dirs()
    tmp_dir = config.VAR / "v2" / "tmp"
    logs_dir = config.VAR / "v2" / "logs"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    logs_dir.mkdir(parents=True, exist_ok=True)
    scenario_path = tmp_dir / f"scenario-{time.time_ns()}.json"
    scenario_path.write_text(json.dumps(scenario, ensure_ascii=False, indent=2), encoding="utf-8")

    env = dict(os.environ)
    env["PYTHONPATH"] = str(config.V2) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONIOENCODING"] = "utf-8"
    if fault_after_tool:
        env["BANDI_FAULT_AFTER_TOOL"] = "1"
    try:
        completed = subprocess.run(
            [sys.executable, "-m", "bandi.worker.agent", "--scenario", str(scenario_path)],
            cwd=str(config.V2),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        stderr = str(exc.stderr or "")
        _save_stderr(logs_dir, stderr)
        return AgentResult("timeout", "failed", True, [], stderr[-2000:], None)
    finally:
        scenario_path.unlink(missing_ok=True)

    events: list[dict[str, Any]] = []
    for line in (completed.stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            events.append(event)
    turn_end = next((event for event in reversed(events) if event.get("type") == "turn_end"), None)
    reason_kind = "missing_turn_end"
    if turn_end is not None:
        reason_kind = str((turn_end.get("reason") or {}).get("kind") or "missing_turn_end")
    outcome, known = outcome_for_reason(reason_kind)
    stderr_tail = (completed.stderr or "")[-2000:]
    _save_stderr(logs_dir, completed.stderr or "")
    return AgentResult(reason_kind, outcome, known, events, stderr_tail, completed.returncode)


def _save_stderr(logs_dir: Path, stderr: str) -> None:
    if not stderr:
        return
    stamp = datetime.now(CST).strftime("%Y%m%d-%H%M%S-%f")
    (logs_dir / f"agent-{stamp}.stderr.log").write_text(stderr, encoding="utf-8")
