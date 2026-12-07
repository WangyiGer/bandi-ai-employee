from __future__ import annotations

import json

from bandi.dispatch.models import from_text
from bandi.feishu import cards


def test_confirm_card_contains_dispatch_info():
    dispatch = from_text("修复登录页报错")
    card = cards.confirm_card(dispatch, 2)
    text = json.dumps(card, ensure_ascii=False)
    assert "已接活" in text
    assert dispatch.dispatch_id in text
    assert "第 2 位" in text


def test_approval_card_has_two_actions():
    card = cards.approval_card("run-1", "apv-1", "fs.delete", "清理旧日志")
    actions = card["elements"][-1]["actions"]
    assert len(actions) == 2
    assert actions[0]["value"]["decision"] == "approved"
    assert actions[1]["value"]["decision"] == "denied"
    assert actions[0]["value"]["kind"] == "run_approval"


def test_agent_approval_card_binds_ids_and_shows_real_args():
    card = cards.agent_approval_card(
        "删除临时文件", task_id="task-1", run_id="run-1",
        pending={"approval_id": "apv-1", "tool": "fs.delete",
                 "args": {"path": "var/tmp/demo.txt"},
                 "messages": [{"role": "assistant", "content": "secret-context"}]},
    )
    text = json.dumps(card, ensure_ascii=False)
    assert "var/tmp/demo.txt" in text
    assert "仅批准本次工具和参数" in text
    actions = card["elements"][-1]["actions"]
    assert [item["value"]["decision"] for item in actions] == ["approved", "denied"]
    for item in actions:
        assert item["value"]["kind"] == "agent_approval"
        assert set(item["value"]) == {"kind", "task_id", "run_id", "approval_id", "decision"}
        assert "messages" not in item["value"]
        assert "args" not in item["value"]


def test_agent_approval_resolved_card_has_no_actions():
    card = cards.agent_approval_resolved_card(
        "删除临时文件", task_id="task-1", run_id="run-1",
        decision="approved", status="running",
    )
    text = json.dumps(card, ensure_ascii=False)
    assert "已通过" in text
    assert "执行中" in text
    assert "task-1" in text
    assert "run-1" in text
    assert '"tag": "button"' not in json.dumps(card.get("elements", []), ensure_ascii=False)


def test_agent_approval_resolved_card_rejected():
    card = cards.agent_approval_resolved_card(
        "删除临时文件", task_id="task-1", run_id="run-1",
        decision="denied", status="cancelled",
    )
    text = json.dumps(card, ensure_ascii=False)
    assert "已拒绝" in text
    assert "危险工具未执行" in text


def test_agent_approval_resolved_card_does_not_claim_success_on_expiry():
    card = cards.agent_approval_resolved_card(
        "删除临时文件", task_id="task-1", run_id="run-1",
        decision="approved", status="cancelled", error="审批超时，M1 已取消；危险工具未执行",
    )
    text = json.dumps(card, ensure_ascii=False)
    assert "审批未生效" in text
    assert "已通过" not in text
    assert "危险工具未执行" in text


def test_agent_accepted_card_shows_single_task_permission():
    card = cards.agent_accepted_card("修改说明", task_id="task-1", write=True)
    text = json.dumps(card, ensure_ascii=False)
    assert "task-1" in text
    assert "**权限**：写" in text


def test_dispatch_approval_card_actions():
    dispatch = from_text("删掉旧日志")
    card = cards.dispatch_approval_card(dispatch, {"kind": "intercept_word", "word": "删"})
    actions = card["elements"][-1]["actions"]
    assert actions[0]["value"]["kind"] == "dispatch_approval"
    assert actions[0]["value"]["dispatch_id"] == dispatch.dispatch_id


def test_result_card_success():
    run = {"run_id": "run-1", "status": "succeeded",
           "budget": {"spent": 132000}}
    card = cards.result_card(run, {"changes": ["a.py", "b.py"], "tests": {"summary": "pytest 全绿"}})
    assert card["header"]["template"] == "green"
    text = json.dumps(card, ensure_ascii=False)
    assert "2 个文件" in text
    assert "$0.1320" in text


def test_result_card_failure():
    card = cards.result_card({"run_id": "run-1", "status": "failed", "budget": {"spent": 0}}, {})
    assert card["header"]["template"] == "red"
    assert "failed" in json.dumps(card, ensure_ascii=False)


def test_alert_card():
    card = cards.alert_card("run-1", "outcome_unknown", "缺回执")
    assert "异常" in json.dumps(card, ensure_ascii=False)
    assert "run-1" in json.dumps(card, ensure_ascii=False)


def test_daily_card_metrics():
    card = cards.daily_card({"runs": 9, "cost_micro_usd": 1830000, "reject_rate": 0.1111},
                            {"results": 6})
    text = json.dumps(card, ensure_ascii=False)
    assert "9" in text
    assert "11.11%" in text
    assert "$1.8300" in text


def test_cards_are_json_serializable():
    dispatch = from_text("修复登录页")
    for card in (cards.confirm_card(dispatch, 1),
                 cards.approval_card("run-1", "apv-1", "fs.delete", "t"),
                 cards.alert_card(None, "x"),
                 cards.daily_card({}, {})):
        json.dumps(card, ensure_ascii=False)
