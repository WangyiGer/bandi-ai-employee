from __future__ import annotations

import pytest

import bandi.local_agent as local_agent
from bandi.local_agent import _capability_tier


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


def test_capability_tier_tracks_permissions():
    assert _capability_tier(write=False, dangerous=False) == 0
    assert _capability_tier(write=True, dangerous=False) == 1
    assert _capability_tier(write=False, dangerous=True) == 2
    assert _capability_tier(write=True, dangerous=True) == 2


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
