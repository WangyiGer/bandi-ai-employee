from __future__ import annotations

from pathlib import Path

from bandi.worker.loop import AgentConfig, AgentLoop, default_system_prompt
from bandi.trace import TraceRecorder, read_trace
from bandi.worker.providers.base import ProviderError, ProviderResponse, ToolCall, Usage
from bandi.worker.tools.executor import ToolResult


class FakeProvider:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0
        self.seen = []

    def chat(self, messages, tools=None, **kwargs):
        self.calls += 1
        self.seen.append([dict(item) for item in messages])
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeExecutor:
    def __init__(self):
        self.calls = []

    def execute(self, tool, args=None, approval_id=None):
        self.calls.append((tool, args, approval_id))
        return ToolResult(tool, True, output="ok", metadata={"approval_id": approval_id})


def response(content="", calls=None, cost=0):
    return ProviderResponse(content=content, tool_calls=calls or [], usage=Usage(cost_micro_usd=cost))


def test_system_prompt_allows_requesting_approval():
    prompt = default_system_prompt({"allow": ["."]})
    assert "M1 审批" in prompt
    assert "approval_required" in prompt
    assert "没有审批时不要调用" not in prompt


def test_completed_after_tool_call(tmp_path):
    provider = FakeProvider([
        response("读文件", [ToolCall("c1", "fs.read", {"path": "a.txt"})]),
        response("完成"),
    ])
    executor = FakeExecutor()
    loop = AgentLoop(provider, executor=executor, config=AgentConfig(max_turns=4))
    result = loop.run("读 a.txt")
    assert result.reason_kind == "completed"
    assert result.outcome == "succeeded"
    assert executor.calls[0][0] == "fs.read"
    assert result.attempts[0]["tool"] == "fs.read"
    assert result.final_content == "完成"


def test_tool_output_is_trimmed_to_history_budget():
    class BigExecutor(FakeExecutor):
        def execute(self, tool, args=None, approval_id=None):
            return ToolResult(tool, True, output="x" * 10_000)

    provider = FakeProvider([
        response("读", [ToolCall("c1", "fs.read", {"path": "a.txt"})]),
        response("完成"),
    ])
    loop = AgentLoop(
        provider,
        executor=BigExecutor(),
        config=AgentConfig(max_turns=2, max_output_chars=5_000, max_history_chars=2_000),
    )
    result = loop.run("读 a.txt")
    assert result.reason_kind == "completed"
    tool_messages = [item for item in provider.seen[1] if item.get("role") == "tool"]
    assert tool_messages
    assert "truncated to fit context budget" in tool_messages[0]["content"]
    assert len(tool_messages[0]["content"]) < 2_100


def test_text_read_tool_call_is_recovered_when_enabled():
    provider = FakeProvider([
        response('{"name":"fs.read","arguments":{"path":"a.txt"}}'),
        response("完成"),
    ])
    executor = FakeExecutor()
    loop = AgentLoop(
        provider,
        executor=executor,
        config=AgentConfig(max_turns=3, recover_text_tool_calls=True),
    )
    result = loop.run("读 a.txt")
    assert result.reason_kind == "completed"
    assert executor.calls[0][0] == "fs.read"
    assert result.attempts[0]["tool"] == "fs.read"
    assert any(event.get("type") == "tool_call_recovered" for event in result.events)


def test_text_write_tool_call_is_not_recovered():
    provider = FakeProvider([
        response('{"name":"fs.write","arguments":{"path":"a.txt","content":"x"}}'),
    ])
    executor = FakeExecutor()
    loop = AgentLoop(
        provider,
        executor=executor,
        config=AgentConfig(max_turns=2, recover_text_tool_calls=True),
    )
    result = loop.run("写 a.txt")
    assert result.reason_kind == "completed"
    assert executor.calls == []
    assert result.attempts == []


def test_max_turns():
    provider = FakeProvider([
        response("继续", [ToolCall("c1", "fs.list", {})]) for _ in range(3)
    ])
    loop = AgentLoop(provider, executor=FakeExecutor(), config=AgentConfig(max_turns=3))
    result = loop.run("列目录")
    assert result.reason_kind == "max_turns"
    assert result.outcome == "failed"


def test_budget_exceeded():
    provider = FakeProvider([response("贵", cost=1000)])
    loop = AgentLoop(provider, executor=FakeExecutor(),
                     config=AgentConfig(max_cost_micro_usd=100))
    result = loop.run("x")
    assert result.reason_kind == "budget_exceeded"
    assert result.outcome == "failed"


def test_dangerous_without_approval_is_denied():
    provider = FakeProvider([response("删", [ToolCall("c1", "fs.delete", {"path": "a"})])])
    loop = AgentLoop(provider, executor=FakeExecutor())
    result = loop.run("删文件")
    assert result.reason_kind == "denied"
    assert result.outcome == "cancelled"


def test_approval_required_returns_pending():
    provider = FakeProvider([response("删", [ToolCall("c1", "fs.delete", {"path": "a"})])])
    gate = lambda tool, args: {"decision": "approval_required", "approval_id": "apv-1"}
    loop = AgentLoop(provider, executor=FakeExecutor(), tool_gate=gate)
    result = loop.run("删文件")
    assert result.reason_kind == "approval_required"
    assert result.pending["approval_id"] == "apv-1"


def test_provider_error_maps_to_failed():
    loop = AgentLoop(FakeProvider([ProviderError("429")]), executor=FakeExecutor())
    result = loop.run("x")
    assert result.reason_kind == "provider_error"
    assert result.outcome == "failed"


def test_unknown_provider_exception_maps_to_failed():
    loop = AgentLoop(FakeProvider([RuntimeError("socket gone")]), executor=FakeExecutor())
    result = loop.run("x")
    assert result.reason_kind == "provider_error"
    assert result.outcome == "failed"
    assert "RuntimeError" in result.error


def test_untrusted_metadata_is_forwarded_in_ack():
    class UntrustedExecutor(FakeExecutor):
        def execute(self, tool, args=None, approval_id=None):
            return ToolResult(tool, True, output="web", metadata={"untrusted": True})

    provider = FakeProvider([
        response("读网页", [ToolCall("c1", "http.get", {"url": "https://example.com"})]),
        response("完成"),
    ])
    acked = []
    loop = AgentLoop(
        provider,
        executor=UntrustedExecutor(),
        tool_gate=lambda tool, args: {"decision": "allowed", "attempt_no": 3},
        tool_ack=lambda tool, attempt_no, receipt: acked.append(receipt),
    )
    loop.run("读网页")
    assert acked and acked[0]["untrusted"] is True


def test_loop_emits_agent_chat_and_tool_spans(tmp_path):
    provider = FakeProvider([
        response("读文件", [ToolCall("c1", "fs.read", {"path": "a.txt"})]),
        response("完成"),
    ])
    loop = AgentLoop(
        provider,
        executor=FakeExecutor(),
        config=AgentConfig(max_turns=4),
        trace=TraceRecorder("run-trace-1", model="test-model", directory=tmp_path),
    )
    result = loop.run("读 a.txt")
    assert result.outcome == "succeeded"
    events = read_trace("run-trace-1", tmp_path)
    names = [item["name"] for item in events]
    assert names.count("invoke_agent") == 1
    assert "chat" in names and "execute_tool" in names
    root = next(item for item in events if item["name"] == "invoke_agent")
    assert all(item["parent_span_id"] == root["span_id"]
               for item in events if item["name"] != "invoke_agent")
    assert root["duration_ms"] >= 0


def test_tool_gate_attempt_no_is_recorded():
    provider = FakeProvider([
        response("写", [ToolCall("c1", "fs.write", {"path": "a", "content": "x"})]),
        response("完成"),
    ])
    gate = lambda tool, args: {"decision": "allowed", "attempt_no": 7, "approval_id": None}
    loop = AgentLoop(provider, executor=FakeExecutor(), tool_gate=gate)
    result = loop.run("写文件")
    assert result.attempts[0]["attempt_no"] == 7


def test_m1_budget_error_stops_loop():
    class BudgetError(Exception):
        code = "budget_exceeded"

    provider = FakeProvider([
        response("写", [ToolCall("c1", "fs.write", {"path": "a", "content": "x"})]),
    ])
    def gate(tool, args):
        raise BudgetError("no budget")
    loop = AgentLoop(provider, executor=FakeExecutor(), tool_gate=gate)
    result = loop.run("写文件")
    assert result.reason_kind == "budget_exceeded"
    assert result.outcome == "failed"


def test_resume_after_approval_completes():
    provider = FakeProvider([
        response("删", [ToolCall("c1", "fs.delete", {"path": "a"})]),
        response("完成"),
    ])
    executor = FakeExecutor()
    calls = {"n": 0}

    def gate(tool, args):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"decision": "approval_required", "approval_id": "apv-1"}
        return {"decision": "allowed", "approval_id": "apv-1", "attempt_no": 9}

    loop = AgentLoop(provider, executor=executor, tool_gate=gate)
    pending = loop.run("删文件")
    assert pending.reason_kind == "approval_required"
    resumed = loop.resume(pending.pending, approval_id="apv-1")
    assert resumed.reason_kind == "completed"
    assert resumed.outcome == "succeeded"
    assert executor.calls[0][2] == "apv-1"
