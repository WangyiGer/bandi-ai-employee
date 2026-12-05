from __future__ import annotations

from bandi.m1client import StubM1Client
from bandi.worker.loop import AgentConfig
from bandi.worker.providers.base import ProviderResponse, ToolCall, Usage
from bandi.worker.runner import run_agent_task
from bandi.worker.tools.executor import ToolResult


class FakeProvider:
    def __init__(self, responses):
        self.responses = list(responses)

    def chat(self, messages, tools=None, **kwargs):
        return self.responses.pop(0)


class FakeExecutor:
    def execute(self, tool, args=None, approval_id=None):
        return ToolResult(tool, True, output="ok")


def started_client():
    client = StubM1Client()
    created = client.create_run("key-1", "dsp-1", "coder-01", 2, 500000)
    client.start_run(created["run_id"], "start-1")
    return client, created["run_id"]


def test_agent_task_acks_through_m1():
    client, run_id = started_client()
    provider = FakeProvider([
        ProviderResponse("读", [ToolCall("c1", "fs.read", {"path": "README.md"})],
                         Usage(10, 5, 1)),
        ProviderResponse("完成", [], Usage(5, 2, 1)),
    ])
    result = run_agent_task(provider=provider, executor=FakeExecutor(), client=client,
                            run_id=run_id, task_text="读 README",
                            config=AgentConfig(max_turns=4))
    assert result.reason_kind == "completed"
    assert result.attempts[0]["attempt_no"] >= 1
    assert client.audit(run_id)["ok"] is True


def test_agent_task_dangerous_waits_for_approval():
    client, run_id = started_client()
    provider = FakeProvider([
        ProviderResponse("删", [ToolCall("c1", "fs.delete", {"path": "x"})], Usage(10, 5, 1)),
    ])
    result = run_agent_task(provider=provider, executor=FakeExecutor(), client=client,
                            run_id=run_id, task_text="删 x")
    assert result.reason_kind == "approval_required"
    assert result.pending["approval_id"].startswith("apv-")
