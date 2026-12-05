"""契约字段映射唯一入口：旧字段 -> v0.5.0，客户端只发 M1 接受的字段。"""

from __future__ import annotations

from typing import Any

from .. import CONTRACT_VERSION, config
from ..errors import LocalInputError
from .models import Dispatch

TIER_BY_ASSIGNEE = {
    "coder-01": 2,
    "reviewer-01": 1,
    "writer-01": 1,
}

LEGACY_FIELD_MAP = {
    "task_text": ("task", "text"),
    "task_title": ("task", "title"),
    "worker": ("assignee",),
    "tier": ("capability_tier",),
    "budget": ("budget_micro_usd",),
}

FORBIDDEN_M1_FIELDS = {"task", "requester", "created_at", "dispatch"}


def tier_for(assignee: str) -> int:
    return TIER_BY_ASSIGNEE.get(assignee, 1)


def budget_for(dispatch: Dispatch) -> int:
    budget = dispatch.task.get("budget_micro_usd", config.DEFAULT_BUDGET_MICRO_USD)
    try:
        value = int(budget)
    except (TypeError, ValueError) as exc:
        raise LocalInputError("task.budget_micro_usd must be an integer") from exc
    if value < 0:
        raise LocalInputError("task.budget_micro_usd must be >= 0")
    return value


def upgrade_legacy(payload: dict[str, Any]) -> dict[str, Any]:
    """旧口径字段集中迁移；别处禁止自己拼字段。"""
    result = dict(payload)
    for legacy, path in LEGACY_FIELD_MAP.items():
        if legacy not in result:
            continue
        value = result.pop(legacy)
        if len(path) == 1:
            result[path[0]] = value
        else:
            nested = dict(result.get(path[0]) or {})
            nested[path[1]] = value
            result[path[0]] = nested
    return result


def to_create_run(dispatch: Dispatch) -> dict[str, Any]:
    request = {
        "idempotency_key": dispatch.idempotency_key,
        "dispatch_id": dispatch.dispatch_id,
        "assignee": dispatch.assignee,
        "capability_tier": tier_for(dispatch.assignee),
        "budget_micro_usd": budget_for(dispatch),
        "contract_version": CONTRACT_VERSION,
        "source": dispatch.source,
        "priority": dispatch.priority,
    }
    forbidden = FORBIDDEN_M1_FIELDS & set(request)
    if forbidden:
        raise LocalInputError(f"forbidden fields leaked to M1: {sorted(forbidden)}")
    return request
