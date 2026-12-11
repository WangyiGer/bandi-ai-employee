"""把真实 AgentLoop 接到调度器：使用 M1 的 run 和工具回执，不另建控制面。"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from .. import config
from ..dispatch.models import Dispatch
from ..trace import TraceRecorder
from .loop import AgentConfig, AgentLoop, AgentRunResult
from .providers.base import Provider
from .runner import M1ToolGate
from .tools.executor import ToolExecutor

DEFAULT_DENY = (".git", ".env", "var/autostart", "var/m1", "tools/apache-maven-3.9.9")


class AgentWorker:
    """在已有 M1 run 上执行模型循环；审批挂起由 Scheduler 持久化。"""

    def __init__(self, provider: Provider, *, root: str | Path = config.ROOT,
                 max_turns: int = 12, timeout: float = 120.0,
                 command_allow: set[str] | None = None):
        self.provider = provider
        self.root = Path(root).resolve()
        self.max_turns = max(1, int(max_turns))
        self.timeout = float(timeout)
        self.command_allow = command_allow or {
            "python", "python.exe", "python3", "pytest", "mvn", "mvn.cmd", "git",
        }

    def _executor(self, dispatch: Dispatch) -> ToolExecutor:
        boundary = dispatch.task.get("boundary") if isinstance(dispatch.task, dict) else {}
        boundary = boundary if isinstance(boundary, dict) else {}
        allow = [str(item) for item in (boundary.get("allow") or [".", "var/v2"])]
        deny = list(DEFAULT_DENY)
        for item in boundary.get("deny") or []:
            text = str(item).replace("\\", "/").strip("/")
            if text and text not in deny:
                deny.append(text)
        return ToolExecutor(
            self.root,
            allow=allow,
            deny=deny,
            http_allow=list(config.HTTP_ALLOW),
            command_allow=self.command_allow,
            timeout=self.timeout,
        )

    def _loop(self, dispatch: Dispatch, client, run_id: str,
              cancel_event: threading.Event | None, *,
              approval_id: str | None = None,
              approval_tool: str | None = None) -> AgentLoop:
        gate = M1ToolGate(client, run_id, approval_id=approval_id,
                          approval_tool=approval_tool)
        return AgentLoop(
            self.provider,
            executor=self._executor(dispatch),
            config=AgentConfig(
                max_turns=self.max_turns,
                max_cost_micro_usd=max(0, int(dispatch.task.get("budget_micro_usd")
                                           or config.DEFAULT_BUDGET_MICRO_USD)),
            ),
            tool_gate=gate,
            tool_ack=gate.ack,
            cancel_event=cancel_event,
            trace=TraceRecorder(run_id, model=str(getattr(self.provider, "model", "") or "")),
        )

    def run(self, dispatch: Dispatch, client, run_id: str, *,
            cancel_event: threading.Event | None = None) -> AgentRunResult:
        boundary = dispatch.task.get("boundary") if isinstance(dispatch.task, dict) else {}
        return self._loop(dispatch, client, run_id, cancel_event).run(
            dispatch.task_text(), boundary=boundary if isinstance(boundary, dict) else None)

    def resume(self, dispatch: Dispatch, client, run_id: str, state: dict[str, Any], *,
               approval_id: str | None = None,
               cancel_event: threading.Event | None = None) -> AgentRunResult:
        tool = str((state or {}).get("tool") or "") or None
        return self._loop(dispatch, client, run_id, cancel_event,
                          approval_id=approval_id, approval_tool=tool).resume(
            state, approval_id=approval_id)
