from __future__ import annotations

import threading
import time

import pytest

import bandi.local_agent as local_agent
from bandi import config
from bandi.local_agent import _capability_tier
from bandi.local_web import LocalTaskService
from bandi.m1client import StubM1Client
from bandi.worker.loop import AgentRunResult
from bandi.worker.providers.base import ProviderResponse, ToolCall, Usage
from bandi.worker.tools.executor import ToolResult


class StartFailClient:
    def __init__(self):
        self.starts = 0
        self.finished = None

    def create_run(self, **kwargs):
        return {"run_id": "run-start-fail"}

    def start_run(self, run_id, key, reserve_micro_usd=None):
        self.starts += 1
        if self.starts == 1:
            raise RuntimeError("start down")
        return {"run_id": run_id, "status": "running"}

    def finish_run(self, run_id, key, outcome, charge, attempts):
        self.finished = (run_id, outcome)
        return {"run_id": run_id, "status": outcome}


class OkClient:
    def __init__(self):
        self.finished = None

    def create_run(self, **kwargs):
        return {"run_id": "run-ok"}

    def start_run(self, run_id, key, reserve_micro_usd=None):
        return {"run_id": run_id, "status": "running"}

    def finish_run(self, run_id, key, outcome, charge, attempts):
        self.finished = (run_id, outcome)
        return {"run_id": run_id, "status": outcome}


class ChargeClient(OkClient):
    def finish_run(self, run_id, key, outcome, charge, attempts):
        self.finished = (run_id, outcome, charge)
        return {"run_id": run_id, "status": outcome, "spent_micro_usd": charge}


def test_capability_tier_tracks_permissions():
    assert _capability_tier(write=False, dangerous=False) == 0
    assert _capability_tier(write=True, dangerous=False) == 1
    assert _capability_tier(write=False, dangerous=True) == 2
    assert _capability_tier(write=True, dangerous=True) == 2


def test_run_task_passes_cancel_event_and_does_not_finish(monkeypatch):
    seen = {}

    def cancelled(**kwargs):
        seen["cancel_event"] = kwargs["cancel_event"]
        return AgentRunResult("cancelled", "cancelled", True, error="cancelled")

    monkeypatch.setattr(local_agent, "OllamaProvider", lambda **kwargs: object())
    monkeypatch.setattr(local_agent, "run_agent_task", cancelled)
    event = threading.Event()
    client = OkClient()
    output = local_agent.run_task(task="读 README", client=client, cancel_event=event)
    assert seen["cancel_event"] is event
    assert output["status"] == "cancelled"
    assert client.finished is None


def test_run_task_charges_reported_usage_up_to_budget(monkeypatch):
    def completed(**kwargs):
        return AgentRunResult("completed", "succeeded", True,
                              usage=Usage(cost_micro_usd=12_000), final_content="ok")

    monkeypatch.setattr(local_agent, "OllamaProvider", lambda **kwargs: object())
    monkeypatch.setattr(local_agent, "run_agent_task", completed)
    client = ChargeClient()
    output = local_agent.run_task(task="读 README", client=client, budget=10_000)
    assert output["charged_micro_usd"] == 10_000
    assert client.finished == ("run-ok", "succeeded", 10_000)


def test_run_task_closes_created_run_when_start_fails(monkeypatch):
    client = StartFailClient()
    with pytest.raises(RuntimeError, match="start down"):
        local_agent.run_task(task="读 README", client=client)
    assert client.starts == 2
    assert client.finished == ("run-start-fail", "failed")


def test_run_task_closes_started_run_when_agent_raises(monkeypatch):
    monkeypatch.setattr(local_agent, "OllamaProvider", lambda **kwargs: object())

    def boom(**kwargs):
        raise RuntimeError("agent down")

    monkeypatch.setattr(local_agent, "run_agent_task", boom)
    client = OkClient()
    with pytest.raises(RuntimeError, match="agent down"):
        local_agent.run_task(task="读 README", client=client)
    assert client.finished == ("run-ok", "failed")


def test_run_task_uses_injected_provider(monkeypatch):
    seen = {}

    def boom(**kwargs):
        seen["provider"] = kwargs["provider"]
        raise RuntimeError("agent down")

    monkeypatch.setattr(local_agent, "run_agent_task", boom)
    provider = object()
    client = OkClient()
    with pytest.raises(RuntimeError, match="agent down"):
        local_agent.run_task(task="读 README", client=client, provider=provider)
    assert seen["provider"] is provider


def test_resume_task_closes_run_when_loop_raises(monkeypatch):
    class BoomLoop:
        def __init__(self, *args, **kwargs):
            pass

        def resume(self, pending, approval_id=None):
            raise RuntimeError("resume down")

    monkeypatch.setattr(local_agent, "OllamaProvider", lambda **kwargs: object())
    monkeypatch.setattr(local_agent, "AgentLoop", BoomLoop)
    client = OkClient()
    with pytest.raises(RuntimeError, match="resume down"):
        local_agent.resume_task(task="继续", run_id="run-ok",
                                pending={"approval_id": "apv-1"}, client=client)
    assert client.finished == ("run-ok", "failed")


def test_agent_loop_second_dangerous_call_requires_new_approval(monkeypatch, tmp_path):
    class FakeProvider:
        def __init__(self):
            self.responses = [
                ProviderResponse("删 a", [ToolCall("c1", "fs.delete", {"path": "a"})],
                                 Usage(1, 1, 1)),
                ProviderResponse("删 b", [ToolCall("c2", "fs.delete", {"path": "b"})],
                                 Usage(1, 1, 1)),
                ProviderResponse("完成", [], Usage(1, 1, 1)),
            ]

        def chat(self, messages, tools=None, **kwargs):
            return self.responses.pop(0)

    class FakeExecutor:
        def __init__(self):
            self.calls = []

        def execute(self, tool, args=None, approval_id=None):
            self.calls.append((tool, args, approval_id))
            return ToolResult(tool, True, output="deleted")

    executor = FakeExecutor()
    monkeypatch.setattr(local_agent, "_executor", lambda: executor)
    client = StubM1Client()
    service = LocalTaskService(db_path=tmp_path / "agent-loop.db", client=client,
                               provider=FakeProvider())

    def wait_for(task_id, predicate):
        deadline = time.time() + 3
        while time.time() < deadline:
            record = service.get(task_id)
            if predicate(record):
                return record
            time.sleep(0.01)
        raise AssertionError("task did not reach expected state")

    try:
        record = service.submit("依次删除 a 和 b", dangerous=True)
        first = wait_for(record["id"], lambda item: item["status"] == "waiting_approval")
        first_approval = first["result"]["pending"]["approval_id"]

        service.approve(record["id"], "approved")
        second = wait_for(
            record["id"],
            lambda item: (item["status"] == "waiting_approval"
                          and item["result"]["pending"]["approval_id"] != first_approval),
        )
        second_approval = second["result"]["pending"]["approval_id"]
        assert second_approval != first_approval
        assert executor.calls == [("fs.delete", {"path": "a"}, first_approval)]

        service.approve(record["id"], "rejected")
        assert service.get(record["id"])["status"] == "cancelled"
        assert client.approvals[second_approval]["decision"] == "denied"
        assert len(executor.calls) == 1
    finally:
        service.close()


def test_executor_honors_http_allow(monkeypatch):
    monkeypatch.setattr(config, "HTTP_ALLOW", ("example.com",))
    executor = local_agent._executor()
    assert executor.http_allow == {"example.com"}
