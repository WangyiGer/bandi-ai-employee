from __future__ import annotations

import pytest

from bandi.conformance import idempotency_key
from bandi.dispatch.models import Dispatch, from_text, route_assignee
from bandi.dispatch.snapshot import budget_for, tier_for, to_create_run, upgrade_legacy
from bandi.errors import LocalInputError


def test_from_text_routes_and_fields():
    dispatch = from_text("把登录页的报错修一下", source="feishu", requester="ou_a")
    assert dispatch.assignee == "coder-01"
    assert dispatch.task["text"].startswith("把登录页")
    assert dispatch.priority == 5
    dispatch.validate()


def test_route_assignee():
    assert route_assignee("补一份 README 文档") == "writer-01"
    assert route_assignee("帮我审查这段代码") == "reviewer-01"
    assert route_assignee("修复登录页") == "coder-01"


def test_empty_text_rejected():
    with pytest.raises(LocalInputError):
        from_text("   ")


def test_invalid_source_rejected():
    dispatch = from_text("修复登录页")
    bad = Dispatch(dispatch.dispatch_id, "sms", dispatch.assignee, 5, dispatch.task,
                   dispatch.requester, dispatch.created_at)
    with pytest.raises(LocalInputError):
        bad.validate()


def test_idempotency_key_is_order_insensitive():
    dispatch = from_text("修复登录页")
    first = dispatch.to_dict()
    second = {key: first[key] for key in reversed(list(first))}
    assert idempotency_key(first) == idempotency_key(second)


def test_idempotency_key_changes_with_text():
    first = from_text("修复登录页")
    second = from_text("修复注册页")
    assert first.idempotency_key != second.idempotency_key


def test_snapshot_maps_only_contract_fields():
    dispatch = from_text("修复登录页", source="desktop")
    request = to_create_run(dispatch)
    assert request["dispatch_id"] == dispatch.dispatch_id
    assert request["assignee"] == "coder-01"
    assert request["capability_tier"] == 2
    assert request["contract_version"] == "v0.5.1"
    assert "task" not in request
    assert "requester" not in request


def test_budget_and_tier():
    dispatch = from_text("修复登录页")
    assert budget_for(dispatch) == 500000
    assert tier_for("coder-01") == 2
    assert tier_for("unknown") == 1


def test_legacy_upgrade():
    upgraded = upgrade_legacy({"task_text": "修一下", "worker": "coder-01", "tier": 2})
    assert upgraded["task"]["text"] == "修一下"
    assert upgraded["assignee"] == "coder-01"
    assert upgraded["capability_tier"] == 2
