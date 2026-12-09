from __future__ import annotations

from datetime import datetime, timedelta, timezone

from bandi.dispatch.models import from_text
from bandi.governance.gate import GovernanceGate
from bandi.governance.store import GovernanceStore

CST = timezone(timedelta(hours=8))


def make_gate(tmp_path):
    store = GovernanceStore(tmp_path / "governance.db")
    return store, GovernanceGate(store)


def test_default_allows(tmp_path):
    store, gate = make_gate(tmp_path)
    decision = gate.can_start_run(from_text("修复登录页"))
    assert decision.allowed is True
    assert decision.need_card is False


def test_switch_off_denies(tmp_path):
    store, gate = make_gate(tmp_path)
    store.set_switch(mode="off")
    decision = gate.can_start_run(from_text("修复登录页"))
    assert decision.allowed is False
    assert decision.reason["kind"] == "switch_off"


def test_outside_window_denies(tmp_path):
    store, gate = make_gate(tmp_path)
    store.set_switch(window="09:00-10:00")
    now = datetime(2026, 12, 5, 11, 0, tzinfo=CST)
    assert gate.can_start_run(from_text("修复登录页"), now).reason["kind"] == "outside_window"


def test_overnight_window_allows(tmp_path):
    store, gate = make_gate(tmp_path)
    store.set_switch(window="22:00-06:00")
    now = datetime(2026, 12, 5, 23, 30, tzinfo=CST)
    assert gate.can_start_run(from_text("修复登录页"), now).allowed is True


def test_invalid_window_fails_closed(tmp_path):
    store, gate = make_gate(tmp_path)
    store.set_switch(window="not-a-window")
    decision = gate.can_start_run(from_text("修复登录页"))
    assert decision.allowed is False
    assert decision.reason["kind"] == "outside_window"


def test_deadman_expired_denies(tmp_path):
    store, gate = make_gate(tmp_path)
    now = datetime(2026, 12, 5, 11, 0, tzinfo=CST)
    store.set_switch(deadman_ttl_sec=60, last_heartbeat=(now - timedelta(hours=2)).isoformat())
    decision = gate.can_start_run(from_text("修复登录页"), now)
    assert decision.allowed is False
    assert decision.reason["kind"] == "deadman_expired"


def test_heartbeat_refreshes_deadman(tmp_path):
    store, gate = make_gate(tmp_path)
    now = datetime(2026, 12, 5, 11, 0, tzinfo=CST)
    store.set_switch(deadman_ttl_sec=600)
    store.heartbeat(now)
    assert gate.can_start_run(from_text("修复登录页"), now).allowed is True


def test_intercept_deny(tmp_path):
    store, gate = make_gate(tmp_path)
    store.add_intercept_word("删", scope="global", action="deny")
    decision = gate.can_start_run(from_text("把生产库的旧表删掉"))
    assert decision.allowed is False
    assert decision.reason["kind"] == "intercept_word"
    assert decision.reason["word"] == "删"


def test_intercept_ask_needs_card(tmp_path):
    store, gate = make_gate(tmp_path)
    store.add_intercept_word("删", scope="item", action="ask")
    decision = gate.can_start_run(from_text("删掉旧日志"))
    assert decision.allowed is False
    assert decision.need_card is True


def test_grant_unlocks_once(tmp_path):
    store, gate = make_gate(tmp_path)
    store.add_intercept_word("删", scope="item", action="ask")
    dispatch = from_text("删掉旧日志")
    store.grant(dispatch.dispatch_id)
    assert gate.can_start_run(dispatch).allowed is True
    second = gate.can_start_run(dispatch)
    assert second.allowed is False
    assert second.need_card is True


def test_grant_does_not_reset_consumed_permission(tmp_path):
    store, gate = make_gate(tmp_path)
    store.add_intercept_word("删", scope="item", action="ask")
    dispatch = from_text("删掉旧日志")
    store.grant(dispatch.dispatch_id)
    assert gate.can_start_run(dispatch).allowed is True
    store.grant(dispatch.dispatch_id)
    second = gate.can_start_run(dispatch)
    assert second.allowed is False
    assert second.need_card is True


def test_mode_ask_needs_card_until_grant(tmp_path):
    store, gate = make_gate(tmp_path)
    store.set_switch(mode="ask")
    dispatch = from_text("修复登录页")
    first = gate.can_start_run(dispatch)
    assert first.allowed is False and first.need_card is True
    store.grant(dispatch.dispatch_id)
    assert gate.can_start_run(dispatch).allowed is True


def test_fail_closed_on_store_error(tmp_path, monkeypatch):
    store, gate = make_gate(tmp_path)

    def boom():
        raise RuntimeError("config unreadable")

    monkeypatch.setattr(store, "get_switch", boom)
    decision = gate.can_start_run(from_text("修复登录页"))
    assert decision.allowed is False
    assert decision.reason["kind"] == "governance_unavailable"


def test_usage_metrics(tmp_path):
    store, _ = make_gate(tmp_path)
    store.record_usage("coder-01", "2026-12-05", runs=1, input_tokens=100,
                       output_tokens=50, cost_micro_usd=10, rejected=False)
    store.record_usage("coder-01", "2026-12-05", runs=1, input_tokens=20,
                       output_tokens=10, cost_micro_usd=20, rejected=True)
    metrics = store.metrics("2026-12-05")
    assert metrics["runs"] == 2
    assert metrics["cost_micro_usd"] == 30
    assert metrics["reject_rate"] == 0.5
    assert store.metrics_by_assignee("2026-12-05")[0]["assignee"] == "coder-01"
