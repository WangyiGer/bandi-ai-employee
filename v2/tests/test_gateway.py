from __future__ import annotations

import json
import time

import pytest

from bandi.dispatch.queue import FileDispatchQueue
from bandi.errors import ConflictError, NotWiredError
from bandi.feishu.dedup import EventDedup
from bandi.feishu.gateway import FeishuGateway
from bandi.feishu.outbox import CardOutbox, DeadletterStore
from bandi.feishu.transport import FakeTransport
from bandi.governance.gate import GovernanceGate
from bandi.governance.store import GovernanceStore
from bandi.ledger import JsonlLedger
from bandi.local_web import LocalTaskService


class FakeScheduler:
    def __init__(self):
        self.ticks = 0
        self.resolved = []

    def tick(self):
        self.ticks += 1

    def on_approval_resolved(self, run_id, approval_id, decision, operator):
        self.resolved.append((run_id, approval_id, decision, operator))


class FakeClient:
    def __init__(self):
        self.calls = []

    def resolve_approval(self, run_id, approval_id, decision, operator, idempotency_key):
        self.calls.append((run_id, approval_id, decision, operator, idempotency_key))
        return {"run_id": run_id, "run_status": "running" if decision == "approved" else "cancelled",
                "side_effects": 0, "card": {"toast": "ok"}}


class ExpiredClient(FakeClient):
    def resolve_approval(self, run_id, approval_id, decision, operator, idempotency_key):
        raise ConflictError("approval expired", status=409, code="approval_expired")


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


def wait_until(predicate, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.01)
    raise AssertionError("condition was not met")


def wait_task(service, task_id):
    return wait_until(lambda: service.get(task_id)
                      if service.get(task_id)["status"] not in ("queued", "running") else None)


def enable_agent(gateway, tmp_path, runner, resumer=None, *, client=None,
                 allowlist=None, max_turns=12):
    client = client or FakeClient()
    service = LocalTaskService(
        runner=runner, resumer=resumer, db_path=tmp_path / "feishu-agent.db",
        client=client, max_turns=max_turns,
    )
    gateway.enable_agent(
        agent_service=service,
        operator_allowlist={"ou_test", "ou_owner"} if allowlist is None else allowlist,
    )
    return service, client


def waiting_result(approval_id="apv-1"):
    return {"status": "waiting_approval", "run_id": "run-wait",
            "pending": {"approval_id": approval_id, "tool": "fs.delete",
                        "args": {"path": "var/tmp/demo.txt"}, "messages": []}}


def success_result(**kwargs):
    return {"status": "succeeded", "content": f"done: {kwargs['task']}",
            "run_id": kwargs.get("run_id") or "run-agent", "attempts": [], "usage": {}}


def agent_action(record, event_id="evt-agent-card", decision="approved", operator="ou_owner",
                 approval_id=None):
    pending = record["result"]["pending"]
    return {
        "header": {"event_id": event_id},
        "operator": {"open_id": operator},
        "action": {"value": {
            "kind": "agent_approval", "task_id": record["id"],
            "run_id": record["run_id"],
            "approval_id": approval_id or pending["approval_id"], "decision": decision,
        }},
    }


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
    assert response["card"]["header"]["template"] == "green"
    assert "已放行" in json.dumps(response["card"], ensure_ascii=False)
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
    assert response["card"]["header"]["template"] == "green"
    assert scheduler.resolved[0][0] == "run-1"
    second = gateway.handle_card_action(action)
    assert second["dup"] is True
    assert len(scheduler.resolved) == 1


def test_run_approval_expired_returns_readonly_card(tmp_path):
    gateway, _, _, _, _, scheduler = build(tmp_path)
    gateway.client = ExpiredClient()
    action = {
        "header": {"event_id": "evt-card-expired"},
        "operator": {"open_id": "ou_owner"},
        "action": {"value": {"kind": "run_approval", "run_id": "run-1",
                              "approval_id": "apv-1", "decision": "approved"}},
    }
    response = gateway.handle_card_action(action)
    assert response["error"] == "approval_expired"
    assert response["run_status"] == "cancelled"
    card_text = json.dumps(response["card"], ensure_ascii=False)
    assert "已过期" in card_text
    assert '"tag": "button"' not in card_text
    assert scheduler.resolved == []


def test_card_action_rejects_non_dict_value(tmp_path):
    gateway, _, _, _, _, _ = build(tmp_path)
    response = gateway.handle_card_action({
        "header": {"event_id": "evt-card-invalid"},
        "operator": {"open_id": "ou_owner"},
        "action": {"value": "not-a-json-object"},
    })
    assert response["error"] == "invalid_action_value"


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
    calls = []

    def runner(**kwargs):
        calls.append(kwargs)
        return success_result(**kwargs)

    service, _ = enable_agent(gateway, tmp_path, runner, max_turns=3)
    try:
        result = gateway.handle_message_event(
            feishu_event("evt-agent", "你的能力有哪些", chat_id="oc_agent"))
        assert result["mode"] == "agent"
        done = wait_task(service, result["task_id"])
        wait_until(lambda: len(transport.sent) >= 2)
        assert done["status"] == "succeeded"
        assert queue.list_pending() == []
        assert calls[0]["write"] is False
        assert calls[0]["dangerous"] is False
        assert calls[0]["max_turns"] == 3
        cards_text = json.dumps([item["card"] for item in transport.sent], ensure_ascii=False)
        assert "done: 你的能力有哪些" in cards_text
        assert {item["receive_id"] for item in transport.sent} == {"oc_agent"}
    finally:
        service.close()


@pytest.mark.parametrize("prefix,write,dangerous", [
    ("权限:写", True, False),
    ("权限:危险", False, True),
    ("权限:写+危险", True, True),
    ("改:", True, False),
    ("写:", True, False),
    ("危险:", False, True),
    ("改+危险:", True, True),
])
def test_agent_permission_prefix_is_scoped_to_one_task(tmp_path, feishu_event,
                                                       prefix, write, dangerous):
    gateway, _, _, _, _, _ = build(tmp_path)
    calls = []

    def runner(**kwargs):
        calls.append(kwargs)
        return success_result(**kwargs)

    service, _ = enable_agent(gateway, tmp_path, runner)
    try:
        result = gateway.handle_message_event(
            feishu_event("evt-permission", f"{prefix} 修改并清理临时文件"))
        wait_task(service, result["task_id"])
        assert calls[0]["task"] == "修改并清理临时文件"
        assert calls[0]["write"] is write
        assert calls[0]["dangerous"] is dangerous

        plain = gateway.handle_message_event(feishu_event("evt-plain", "只读项目说明"))
        wait_task(service, plain["task_id"])
        assert calls[1]["write"] is False
        assert calls[1]["dangerous"] is False
    finally:
        service.close()


def test_agent_permission_validation_and_allowlist(tmp_path, feishu_event):
    gateway, _, _, transport, _, _ = build(tmp_path)
    service, _ = enable_agent(gateway, tmp_path, success_result, allowlist=set())
    try:
        denied = gateway.handle_message_event(feishu_event("evt-denied", "权限:危险 删除文件"))
        assert denied["error"] == "agent_permission_denied"
        assert service.list() == []
        assert "无权限" in json.dumps(transport.sent[-1]["card"], ensure_ascii=False)
    finally:
        service.close()

    other_root = tmp_path / "invalid"
    other_root.mkdir()
    gateway, _, _, _, _, _ = build(other_root)
    service, _ = enable_agent(gateway, other_root, success_result)
    try:
        for event_id, text in (("evt-bad-mode", "权限:管理员 删除文件"),
                               ("evt-empty-task", "权限:写"),
                               ("evt-empty-alias", "改:")):
            result = gateway.handle_message_event(feishu_event(event_id, text))
            assert result["error"] == "invalid_agent_permission"
        assert service.list() == []
    finally:
        service.close()


def test_dispatch_prefix_bypasses_agent(tmp_path, feishu_event):
    gateway, queue, _, transport, _, _ = build(tmp_path)
    service, _ = enable_agent(gateway, tmp_path, success_result)
    try:
        result = gateway.handle_message_event(feishu_event("evt-dispatch", "派单:修复登录页"))
        assert result["allowed"] is True
        assert len(queue.list_pending()) == 1
        assert service.list() == []
        assert "🛠" in transport.sent[-1]["card"]["header"]["title"]["content"]
    finally:
        service.close()


def test_agent_approval_resumes_and_returns_to_original_chat(tmp_path, feishu_event):
    gateway, _, _, transport, _, scheduler = build(tmp_path)
    service, client = enable_agent(gateway, tmp_path, lambda **kwargs: waiting_result(),
                                   success_result)
    try:
        accepted = gateway.handle_message_event(
            feishu_event("evt-danger", "权限:危险 删除临时文件", chat_id="oc_original"))
        waiting = wait_task(service, accepted["task_id"])
        assert waiting["status"] == "waiting_approval"
        wait_until(lambda: len(transport.sent) >= 2)
        approval_text = json.dumps(transport.sent[-1]["card"], ensure_ascii=False)
        assert "var/tmp/demo.txt" in approval_text
        assert "agent_approval" in approval_text

        denied = gateway.handle_card_action(agent_action(
            waiting, event_id="evt-not-operator", operator="ou_other"))
        assert denied["error"] == "agent_operator_denied"
        assert client.calls == []

        response = gateway.handle_card_action(agent_action(waiting))
        assert response["decision"] == "approved"
        assert response["card"]["header"]["template"] == "green"
        card_text = json.dumps(response["card"], ensure_ascii=False)
        assert "已通过" in card_text
        assert '"tag": "button"' not in card_text
        done = wait_task(service, accepted["task_id"])
        wait_until(lambda: len(transport.sent) >= 3)
        assert done["status"] == "succeeded"
        assert len(client.calls) == 1
        assert scheduler.resolved == []
        assert transport.sent[-1]["receive_id"] == "oc_original"
        assert "done: 删除临时文件" in json.dumps(transport.sent[-1]["card"], ensure_ascii=False)

        duplicate = gateway.handle_card_action(agent_action(waiting, event_id="evt-duplicate"))
        assert duplicate["toast"] == "审批已处理，无需重复操作"
        assert len(client.calls) == 1
    finally:
        service.close()


def test_second_dangerous_action_invalidates_old_card(tmp_path, feishu_event):
    gateway, _, _, transport, _, _ = build(tmp_path)
    service, client = enable_agent(gateway, tmp_path, lambda **kwargs: waiting_result(),
                                   lambda **kwargs: waiting_result("apv-2"))
    try:
        accepted = gateway.handle_message_event(feishu_event("evt-two", "权限:危险 删除两个文件"))
        first = wait_task(service, accepted["task_id"])
        gateway.handle_card_action(agent_action(first, event_id="evt-first"))
        second = wait_until(lambda: service.get(accepted["task_id"])
                            if service.get(accepted["task_id"])["status"] == "waiting_approval"
                            and service.get(accepted["task_id"])["result"]["pending"]["approval_id"]
                            == "apv-2" else None)
        wait_until(lambda: len(transport.sent) >= 3)

        stale = gateway.handle_card_action(agent_action(
            first, event_id="evt-stale", approval_id="apv-1"))
        assert stale["error"] == "stale_agent_approval"
        assert "过期" in json.dumps(stale["card"], ensure_ascii=False)
        assert len(client.calls) == 1

        rejected = gateway.handle_card_action(agent_action(
            second, event_id="evt-reject-second", decision="denied"))
        assert rejected["run_status"] == "cancelled"
        assert service.get(accepted["task_id"])["status"] == "cancelled"
        assert client.calls[-1][2] == "denied"
    finally:
        service.close()


def test_expired_agent_approval_cancels_and_notifies(tmp_path, feishu_event):
    gateway, _, _, transport, _, _ = build(tmp_path)
    service, _ = enable_agent(gateway, tmp_path, lambda **kwargs: waiting_result(),
                              success_result, client=ExpiredClient())
    try:
        accepted = gateway.handle_message_event(feishu_event("evt-expiry", "权限:危险 删除文件"))
        waiting = wait_task(service, accepted["task_id"])
        response = gateway.handle_card_action(agent_action(waiting, event_id="evt-expired-card"))
        assert response["run_status"] == "cancelled"
        assert "超时" in service.get(accepted["task_id"])["error"]
        wait_until(lambda: len(transport.sent) >= 3)
        assert "cancelled" in json.dumps(transport.sent[-1]["card"], ensure_ascii=False)
    finally:
        service.close()


def test_waiting_agent_approval_survives_service_restart(tmp_path, feishu_event):
    gateway, _, _, _, _, _ = build(tmp_path)
    first, _ = enable_agent(gateway, tmp_path, lambda **kwargs: waiting_result(), success_result)
    accepted = gateway.handle_message_event(
        feishu_event("evt-restart", "权限:危险 删除文件", chat_id="oc_restart"))
    wait_task(first, accepted["task_id"])
    first.close()

    restart_root = tmp_path / "restart"
    restart_root.mkdir()
    gateway2, _, _, transport2, _, _ = build(restart_root)
    second = LocalTaskService(runner=success_result, resumer=success_result,
                              db_path=tmp_path / "feishu-agent.db", client=FakeClient())
    gateway2.enable_agent(agent_service=second,
                          operator_allowlist={"ou_test", "ou_owner"})
    try:
        restored = second.get(accepted["task_id"])
        assert restored["status"] == "waiting_approval"
        assert restored["context"]["chat_id"] == "oc_restart"
        assert transport2.sent == []
        response = gateway2.handle_card_action(agent_action(restored, event_id="evt-after-restart"))
        assert response["decision"] == "approved"
        assert wait_task(second, accepted["task_id"])["status"] == "succeeded"
        wait_until(lambda: len(transport2.sent) >= 1)
        assert transport2.sent[-1]["receive_id"] == "oc_restart"
    finally:
        second.close()

