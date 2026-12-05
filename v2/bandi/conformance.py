"""跨语言 conformance 的纯函数集合。

Python 与 Java 各实现一份，输入同一份 vendor/m1-contract/fixtures，输出
JCS 规范化字节与 sha256，逐字节对拍。这里的函数不允许带 I/O、时钟和随机数。
"""

from __future__ import annotations

from typing import Any, Iterable

from .jcs import sha256_hex

GENESIS_DIGEST = "0" * 64


def idempotency_payload(dispatch: dict[str, Any]) -> dict[str, Any]:
    task = dispatch.get("task") or {}
    boundary = task.get("boundary") or {}
    return {
        "assignee": dispatch["assignee"],
        "requester": dispatch.get("requester", ""),
        "source": dispatch.get("source", ""),
        "task": {
            "boundary": {
                "allow": list(boundary.get("allow") or []),
                "deny": list(boundary.get("deny") or []),
            },
            "text": task.get("text", ""),
            "title": task.get("title", ""),
        },
    }


def idempotency_key(dispatch: dict[str, Any]) -> str:
    return sha256_hex(idempotency_payload(dispatch))


def transition_decision(contract: dict[str, Any], from_status: str, to_status: str) -> dict[str, Any]:
    states = set(contract.get("states") or [])
    if from_status not in states or to_status not in states:
        return {"allowed": False, "reason": "unknown_state"}
    for edge in contract.get("forbidden") or []:
        if edge.get("from") == from_status and edge.get("to") == to_status:
            return {"allowed": False, "reason": "forbidden"}
    for edge in contract.get("transitions") or []:
        if edge.get("from") == from_status and edge.get("to") == to_status and edge.get("allowed"):
            return {"allowed": True, "reason": "ok"}
    return {"allowed": False, "reason": "illegal"}


def budget_reserve(limit: int, spent: int, reserved: int, request: int) -> dict[str, Any]:
    if min(limit, spent, reserved, request) < 0:
        return {"ok": False, "error": "invalid_amount"}
    available = limit - spent - reserved
    if request > available:
        return {
            "ok": False,
            "error": "budget_exceeded",
            "available": available,
            "requested": request,
        }
    reserved_after = reserved + request
    return {
        "ok": True,
        "reserved_after": reserved_after,
        "remaining": limit - spent - reserved_after,
    }


def budget_charge(limit: int, spent: int, reserved: int, charge: int) -> dict[str, Any]:
    if min(limit, spent, reserved, charge) < 0:
        return {"ok": False, "error": "invalid_amount"}
    if charge > reserved:
        return {
            "ok": False,
            "error": "budget_exceeded",
            "available": reserved,
            "requested": charge,
        }
    spent_after = spent + charge
    released = reserved - charge
    return {
        "ok": True,
        "spent_after": spent_after,
        "reserved_after": 0,
        "remaining": limit - spent_after,
        "released": released,
    }


def pep_decision(tools_contract: dict[str, Any], capability_tier: int, tool_name: str) -> dict[str, Any]:
    registry = {tool["name"]: tool for tool in tools_contract.get("tools") or []}
    tool = registry.get(tool_name)
    if tool is None:
        return {"decision": "denied", "reason": "unknown_tool", "tool": tool_name}
    if int(tool.get("min_tier", 0)) > capability_tier:
        return {
            "decision": "denied",
            "reason": "capability_tier",
            "tool": tool_name,
            "min_tier": int(tool["min_tier"]),
        }
    if tool.get("requires_approval") or tool.get("danger"):
        return {
            "decision": "approval_required",
            "tool": tool_name,
            "min_tier": int(tool["min_tier"]),
        }
    return {
        "decision": "allowed",
        "tool": tool_name,
        "min_tier": int(tool["min_tier"]),
    }


def finish_plan(attempts: Iterable[dict[str, Any]], requested_outcome: str) -> dict[str, Any]:
    unacked = [
        int(attempt["attempt_no"])
        for attempt in attempts
        if attempt.get("status") != "acked"
    ]
    if unacked:
        return {
            "status": "outcome_unknown",
            "reason": "unacked_attempts",
            "unacked": sorted(unacked),
        }
    return {"status": requested_outcome, "reason": "all_receipts_acked"}


def audit_digest(
    run_id: str,
    seq_no: int,
    event_type: str,
    payload: dict[str, Any],
    prev_digest: str,
) -> str:
    return sha256_hex(
        {
            "seq_no": seq_no,
            "event_type": event_type,
            "run_id": run_id,
            "payload": payload,
            "prev_digest": prev_digest,
        }
    )


def allowed_tools(tools_contract: dict[str, Any], capability_tier: int) -> list[str]:
    return [
        tool["name"]
        for tool in tools_contract.get("tools") or []
        if int(tool.get("min_tier", 0)) <= capability_tier
        and not tool.get("requires_approval")
        and not tool.get("danger")
    ]
