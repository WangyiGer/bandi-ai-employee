from __future__ import annotations

import json
import threading
import time

import pytest

from bandi.dispatch.queue import FileDispatchQueue
from bandi.errors import NotWiredError
from bandi.feishu.dedup import EventDedup
from bandi.feishu.gateway import FeishuGateway
from bandi.feishu.outbox import CardOutbox, DeadletterStore
from bandi.feishu.transport import FakeTransport
from bandi.governance.gate import GovernanceGate
from bandi.governance.store import GovernanceStore
from bandi.ledger import JsonlLedger


class FakeScheduler:
    def __init__(self):
        self.ticks = 0
        self.resolved = []

    def tick(self):
        self.ticks += 1

    def on_approval_resolved(self, run_id, approval_id, decision, operator):
        self.resolved.append((run_id, approval_id, decision, operator))


class FakeClient:
    def resolve_approval(self, run_id, approval_id, decision, operator, idempotency_key):
        return {"run_id": run_id, "run_status": "running" if decision == "approved" else "cancelled",
                "side_effects": 0, "card": {"toast": "ok"}}


def build(tmp_path, *, mode="on"):
    store = GovernanceStore(tmp_path / "governance.db")
    store.set_switch(mode=mode)
    queue = FileDispatchQueue(tmp_path / "queue")
    dedup = EventDedup(JsonlLedger(tmp_path / "events.jsonl"))
    transport = FakeTransport()
    outbox = CardOutbox(transport, DeadletterStore(tmp_path / "outbox.db"))
    scheduler = FakeScheduler()
    gateway = FeishuGateway(queue, GovernanceGate(store), dedup, outbox,
                            client=FakeClient(), scheduler=scheduler)
    return gateway, queue, dedup, transport, store, scheduler


def test_allowed_event_creates_dispatch_and_confirm_card(tmp_path, feishu_event):
    gateway, queue, dedup, transport, store, scheduler = build(tmp_path)
    result = gateway.handle_message_event(feishu_event("evt-1", "修复登录页报错"))
    assert result["dup"] is False
    assert result["allowed"] is True
    assert len(queue.list_pending()) == 1
    assert transport.sent[0]["card"]["header"]["title"]["content"].startswith("🛠")
    assert dedup.seen("evt-1")


def test_duplicate_event_is_dropped(tmp_path, feishu_event):
    gateway, queue, dedup, transport, _, _ = build(tmp_path)
    gateway.handle_message_event(feishu_event("evt-1", "修复登录页"))
    second = gateway.handle_message_event(feishu_event("evt-1", "修复登录页"))
    assert second["dup"] is True
    assert len(queue.list_pending()) == 1
    assert len(transport.sent) == 1


def test_switch_off_returns_alert(tmp_path, feishu_event):
    gateway, queue, dedup, transport, _, _ = build(tmp_path, mode="off")
    result = gateway.handle_message_event(feishu_event("evt-1", "修复登录页"))
    assert result["allowed"] is False
    assert queue.list_pending() == []
    assert transport.sent[0]["card"]["header"]["title"]["content"].startswith("🚨")


def test_mode_ask_creates_approval_card_and_awaits(tmp_path, feishu_event):
    gateway, queue, dedup, transport, _, _ = build(tmp_path, mode="ask")
    result = gateway.handle_message_event(feishu_event("evt-1", "修复登录页"))
    assert result["need_card"] is True
    assert queue.list_pending() == []
    payload = list((tmp_path / "queue" / "awaiting_approval").glob("*.json"))
    assert len(payload) == 1
    assert transport.sent[0]["card"]["header"]["title"]["content"].startswith("⚠️ 派活待确认")


def test_dispatch_approval_releases_to_queue(tmp_path, feishu_event):
    gateway, queue, dedup, transport, store, scheduler = build(tmp_path, mode="ask")
    result = gateway.handle_message_event(feishu_event("evt-1", "修复登录页"))
    dispatch_id = result["dispatch_id"]
    action = {
        "header": {"event_id": "evt-card-1"},
        "operator": {"open_id": "ou_owner"},
        "action": {"value": {"kind": "dispatch_approval", "dispatch_id": dispatch_id,
                              "decision": "approved"}},
    }
    response = gateway.handle_card_action(action)
    assert response["decision"] == "approved"
    assert len(queue.list_pending()) == 1
    assert scheduler.ticks == 1


def test_dispatch_denial_moves_to_dead(tmp_path, feishu_event):
    gateway, queue, _, _, _, _ = build(tmp_path, mode="ask")
    result = gateway.handle_message_event(feishu_event("evt-1", "修复登录页"))
    action = {
        "header": {"event_id": "evt-card-1"},
        "operator": {"open_id": "ou_owner"},
        "action": {"value": {"kind": "dispatch_approval", "dispatch_id": result["dispatch_id"],
                              "decision": "denied"}},
    }
    gateway.handle_card_action(action)
    assert queue.find(result["dispatch_id"])["_queue"]["status"] == "dead"


def test_run_approval_card_action_calls_m1(tmp_path):
    gateway, _, _, _, _, scheduler = build(tmp_path)
    action = {
        "header": {"event_id": "evt-card-2"},
        "operator": {"open_id": "ou_owner"},
        "action": {"value": {"kind": "run_approval", "run_id": "run-1",
                              "approval_id": "apv-1", "decision": "approved"}},
    }
    response = gateway.handle_card_action(action)
    assert response["decision"] == "approved"
    assert scheduler.resolved[0][0] == "run-1"
    second = gateway.handle_card_action(action)
    assert second["dup"] is True
    assert len(scheduler.resolved) == 1


def test_empty_text_sends_alert(tmp_path, feishu_event):
    gateway, queue, _, transport, _, _ = build(tmp_path)
    result = gateway.handle_message_event(feishu_event("evt-empty", "   "))
    assert result["error"] == "empty_text"
    assert transport.sent[0]["card"]["header"]["title"]["content"].startswith("🚨")


def test_long_connection_is_explicitly_not_wired(tmp_path):
    gateway, _, _, _, _, _ = build(tmp_path)
    with pytest.raises(NotWiredError):
        gateway.run_long_connection()


def test_long_connection_delegates_to_real_transport(tmp_path):
    gateway, _, _, _, _, _ = build(tmp_path)

    class Runner:
        def __init__(self):
            self.called_with = None

        def run_long_connection(self, target):
            self.called_with = target

    runner = Runner()
    gateway.outbox.transport = runner
    gateway.run_long_connection()
    assert runner.called_with is gateway


def test_agent_mode_answers_question_without_dispatch(tmp_path, feishu_event):
    gateway, queue, _, transport, _, _ = build(tmp_path)
    done = threading.Event()
    calls = {}

    def runner(**kwargs):
        calls.update(kwargs)
        done.set()
        return {"status": "succeeded", "content": "我是 Agent，可以读代码和回答问题。",
                "run_id": "run-agent"}

    gateway.enable_agent(agent_runner=runner, agent_provider=object(),
                         agent_model="test-model", agent_base_url="http://model",
                         agent_max_turns=3)
    result = gateway.handle_message_event(feishu_event("evt-agent", "你的能力有哪些"))
    assert result["mode"] == "agent"
    assert done.wait(3)
    for _ in range(200):
        if len(transport.sent) >= 2:
            break
        time.sleep(0.01)
    assert queue.list_pending() == []
    assert calls["write"] is False
    assert calls["dangerous"] is False
    assert calls["max_turns"] == 3
    cards = json.dumps([item["card"] for item in transport.sent], ensure_ascii=False)
    assert "我是 Agent" in cards

