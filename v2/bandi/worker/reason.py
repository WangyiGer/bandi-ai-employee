"""turn_end.reason.kind -> 成败：只认结构化信号，stderr 不参与判定（红线 R6）。"""

from __future__ import annotations

REASON_OUTCOME = {
    "completed": "succeeded",
    "failed": "failed",
    "refused": "failed",
    "max_turns": "failed",
    "interrupted": "failed",
    "timeout": "failed",
    "denied": "cancelled",
    "cancelled": "cancelled",
    "approval_required": "waiting_approval",
    "budget_exceeded": "failed",
    "provider_error": "failed",
    "m1_error": "failed",
    "missing_turn_end": "failed",
}


def outcome_for_reason(kind: str) -> tuple[str, bool]:
    """返回 (outcome, known)。未知值一律按失败，不猜。"""
    if kind in REASON_OUTCOME:
        return REASON_OUTCOME[kind], True
    return "failed", False
