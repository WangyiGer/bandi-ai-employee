from __future__ import annotations

from pathlib import Path

from bandi.dispatch.models import from_text
from bandi.dispatch.queue import FileDispatchQueue
from bandi.feishu.outbox import CardOutbox, DeadletterStore
from bandi.feishu.transport import FakeTransport
from bandi.governance.gate import GovernanceGate
from bandi.governance.store import GovernanceStore
from bandi.m1client import StubM1Client
from bandi.scheduler.scheduler import PendingStore, Scheduler
from bandi.worker.agent_worker import AgentWorker
from bandi.worker.providers.base import ProviderResponse, ToolCall, Usage


class ScriptedProvider:
    def __init__(self, responses):
        self.responses = list(responses)

    def chat(self, messages, tools=None, **kwargs):
        if not self.responses:
            raise AssertionError("provider response script exhausted")
        return self.responses.pop(0)


def build_agent_scheduler(tmp_path: Path, provider):
    store = GovernanceStore(tmp_path / "governance.db")
    queue = FileDispatchQueue(tmp_path / "queue")
    transport = FakeTransport()
    outbox = CardOutbox(transport, DeadletterStore(tmp_path / "outbox.db"))
    client = StubM1Client()
    pending = PendingStore(tmp_path / "scheduler.db")
    scheduler = Scheduler(
        queue, client, GovernanceGate(store), outbox, store,
        pool_size=2, pending_store=pending, run_agent=False,
        agent_worker=AgentWorker(provider, root=tmp_path, max_turns=4),
    )
    return scheduler, queue, client, transport, pending


def write_then_finish(path: str) -> list[ProviderResponse]:
    return [
        ProviderResponse(
            tool_calls=[ToolCall("call-write", "fs.write",
                                 {"path": path, "content": "hello agent\n"})],
            usage=Usage(prompt_tokens=100, completion_tokens=20, cost_micro_usd=1200),
        ),
        ProviderResponse(
            content="已写入并完成",
            usage=Usage(prompt_tokens=50, completion_tokens=10, cost_micro_usd=800),
        ),
    ]


def test_agent_scheduler_runs_model_and_tools(tmp_path):
    provider = ScriptedProvider(write_then_finish("v2/work/agent.md"))
    scheduler, queue, client, transport, pending = build_agent_scheduler(tmp_path, provider)
    dispatch = from_text("写一个 Agent 文件", source="verify")
    queue.submit(dispatch)

    assert scheduler.tick() == 1
    payload = queue.find(dispatch.dispatch_id)
    assert payload["_queue"]["status"] == "done"
    run_id = payload["_queue"]["run_id"]
    run = client.get_run(run_id)
    assert run["status"] == "succeeded"
    assert (tmp_path / "v2" / "work" / "agent.md").read_text(encoding="utf-8") == "hello agent\n"
    assert run["budget"]["spent"] == 2000
    assert any("Agent" in str(item["card"]) for item in transport.sent)


def test_agent_executor_denies_token_directory(tmp_path):
    token = tmp_path / "var" / "autostart" / "m1-token.txt"
    token.parent.mkdir(parents=True)
    token.write_text("secret\n", encoding="utf-8")
    dispatch = from_text("读取 token", source="verify")
    dispatch.task["boundary"] = {"allow": ["var"], "deny": []}
    worker = AgentWorker(ScriptedProvider([]), root=tmp_path)
    result = worker._executor(dispatch).execute(
        "fs.read", {"path": "var/autostart/m1-token.txt"})
    assert result.ok is False
    assert "denied" in result.error


def test_agent_scheduler_waits_for_approval_and_resumes(tmp_path):
    target = tmp_path / "var" / "v2" / "tmp" / "old.log"
    target.parent.mkdir(parents=True)
    target.write_text("old\n", encoding="utf-8")
    provider = ScriptedProvider([
        ProviderResponse(
            tool_calls=[ToolCall("call-delete", "fs.delete", {"path": "var/v2/tmp/old.log"})],
            usage=Usage(cost_micro_usd=500),
        ),
        ProviderResponse(content="已删除", usage=Usage(cost_micro_usd=500)),
    ])
    scheduler, queue, client, transport, pending = build_agent_scheduler(tmp_path, provider)
    dispatch = from_text("删掉旧日志", source="verify")
    dispatch.task["boundary"] = {"allow": ["var/v2"], "deny": []}
    queue.submit(dispatch)

    assert scheduler.tick() == 1
    payload = queue.find(dispatch.dispatch_id)
    assert payload["_queue"]["status"] == "awaiting_approval"
    run_id = payload["_queue"]["run_id"]
    approval_id = payload["_queue"]["approval_id"]
    assert target.exists()
    saved = pending.get(run_id)
    assert saved["kind"] == "agent"

    client.resolve_approval(run_id, approval_id, "approved", "ou_owner", f"ap-{run_id}")
    result = scheduler.on_approval_resolved(run_id, approval_id, "approved", "ou_owner")
    assert result["status"] == "succeeded"
    assert not target.exists()
    assert queue.find(dispatch.dispatch_id)["_queue"]["status"] == "done"
    assert client.get_run(run_id)["status"] == "succeeded"
