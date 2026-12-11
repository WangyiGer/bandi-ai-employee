"""把 AgentLoop 接到 M1：工具先过 PEP，执行后 ack；审批挂起原样返回。"""

from __future__ import annotations

import threading
from typing import Any

from .loop import AgentConfig, AgentLoop, AgentRunResult
from .providers.base import Provider
from .tools.executor import ToolExecutor
from ..trace import TraceRecorder


class M1ToolGate:
    def __init__(self, client, run_id: str, approval_id: str | None = None,
                 approval_tool: str | None = None):
        self.client = client
        self.run_id = run_id
        self.approval_id = approval_id
        self.approval_tool = approval_tool

    def __call__(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        # 审批只绑定被批准的那个工具；审批后的后续读操作不能继续携带它。
        approval = (self.approval_id
                    if self.approval_id and (self.approval_tool is None or tool == self.approval_tool)
                    else None)
        if approval is not None:
            self.approval_id = None
            self.approval_tool = None
        return self.client.tool_call(self.run_id, tool, args,
                                     approval_id=approval)

    def ack(self, tool: str, attempt_no: int, receipt: dict[str, Any]) -> None:
        self.client.ack_tool(self.run_id, attempt_no, receipt)


def run_agent_task(*, provider: Provider, executor: ToolExecutor, client,
                   run_id: str, task_text: str, boundary: dict[str, Any] | None = None,
                   config: AgentConfig | None = None,
                   cancel_event: threading.Event | None = None) -> AgentRunResult:
    gate = M1ToolGate(client, run_id)
    loop = AgentLoop(
        provider,
        executor=executor,
        config=config,
        tool_gate=gate,
        tool_ack=gate.ack,
        cancel_event=cancel_event,
        trace=TraceRecorder(run_id, model=str(getattr(provider, "model", "") or "")),
    )
    return loop.run(task_text, boundary=boundary)
