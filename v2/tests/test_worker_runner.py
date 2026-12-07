from __future__ import annotations

import threading

from bandi.m1client import StubM1Client
from bandi.worker.loop import AgentConfig
from bandi.worker.providers.base import ProviderResponse, ToolCall, Usage
from bandi.worker.runner import M1ToolGate, run_agent_task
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


def test_agent_task_stops_before_model_when_cancelled():
    client, run_id = started_client()
    event = threading.Event()
    event.set()

    class FailingProvider:
        def chat(self, messages, tools=None, **kwargs):
            raise AssertionError("provider must not be called after cancellation")

    result = run_agent_task(provider=FailingProvider(), executor=FakeExecutor(), client=client,
                            run_id=run_id, task_text="读 README", cancel_event=event)
    assert result.reason_kind == "cancelled"
    assert result.attempts == []


def test_agent_task_cancels_before_tool_execution():
    client, run_id = started_client()
    event = threading.Event()
    executed = []

    class ProviderCancelsDuringChat:
        def chat(self, messages, tools=None, **kwargs):
            event.set()
            return ProviderResponse("读", [ToolCall("c1", "fs.read", {"path": "README.md"})],
                                    Usage(10, 5, 1))

    class RecordingExecutor:
        def execute(self, tool, args=None, approval_id=None):
            executed.append(tool)
            return ToolResult(tool, True, output="ok")

    result = run_agent_task(provider=ProviderCancelsDuringChat(), executor=RecordingExecutor(),
                            client=client, run_id=run_id, task_text="读 README",
                            cancel_event=event)
    assert result.reason_kind == "cancelled"
    assert executed == []
    assert result.attempts == []


def test_agent_task_acks_tool_completed_before_cancel():
    client, run_id = started_client()
    event = threading.Event()

    class ExecutorCancelsDuringTool:
        def execute(self, tool, args=None, approval_id=None):
            event.set()
            return ToolResult(tool, True, output="ok")

    provider = FakeProvider([
        ProviderResponse("读", [ToolCall("c1", "fs.read", {"path": "README.md"})],
                         Usage(10, 5, 1)),
    ])
    result = run_agent_task(provider=provider, executor=ExecutorCancelsDuringTool(),
                            client=client, run_id=run_id, task_text="读 README",
                            cancel_event=event)
    assert result.reason_kind == "cancelled"
    assert len(result.attempts) == 1
    assert result.attempts[0]["tool"] == "fs.read"


def test_gate_consumes_recovery_approval_only_once():
    class RecordingClient:
        def __init__(self):
            self.calls = []

        def tool_call(self, run_id, tool, args, approval_id=None):
            self.calls.append((tool, approval_id))
            return {"decision": "allowed", "attempt_no": 1}

    client = RecordingClient()
    gate = M1ToolGate(client, "run-1", approval_id="apv-1",
                      approval_tool="fs.delete")
    gate("fs.delete", {"path": "x"})
    gate("fs.delete", {"path": "y"})
    gate("fs.read", {"path": "x"})
    assert client.calls == [
        ("fs.delete", "apv-1"), ("fs.delete", None), ("fs.read", None),
    ]
