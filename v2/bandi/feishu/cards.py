"""飞书卡片：纯函数构造，方便单测与快照；不在这里发网络请求。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from ..dispatch.models import Dispatch

CST = timezone(timedelta(hours=8))


def _header(title: str, template: str = "blue") -> dict[str, Any]:
    return {
        "template": template,
        "title": {"tag": "plain_text", "content": title},
    }


def _div(content: str) -> dict[str, Any]:
    return {"tag": "div", "text": {"tag": "lark_md", "content": content}}


def _button(text: str, kind: str, value: dict[str, Any]) -> dict[str, Any]:
    return {
        "tag": "button",
        "text": {"tag": "plain_text", "content": text},
        "type": kind,
        "value": value,
    }


def confirm_card(dispatch: Dispatch, position: int) -> dict[str, Any]:
    return {
        "config": {"wide_screen_mode": True},
        "header": _header("🛠 已接活", "blue"),
        "elements": [
            _div(f"**任务**：{dispatch.task_title()}"),
            _div(f"**派给**：{dispatch.assignee}　**排队位置**：第 {position} 位"),
            _div(f"**派单号**：{dispatch.dispatch_id}"),
        ],
    }


def agent_accepted_card(task: str, *, task_id: str | None = None,
                        write: bool = False, dangerous: bool = False) -> dict[str, Any]:
    permission = "只读"
    if write and dangerous:
        permission = "写+危险"
    elif write:
        permission = "写"
    elif dangerous:
        permission = "危险"
    lines = [f"**任务**：{task[:500]}", f"**权限**：{permission}"]
    if task_id:
        lines.append(f"**task**：{task_id}")
    return {
        "config": {"wide_screen_mode": True},
        "header": _header("🤖 已接活", "blue"),
        "elements": [
            _div("\n".join(lines)),
            _div("正在由 Agent 读取上下文并执行，完成后回结果。"),
        ],
    }


def agent_result_card(task: str, result: dict[str, Any], *,
                      task_id: str | None = None) -> dict[str, Any]:
    status = str(result.get("status") or "unknown")
    ok = status == "succeeded"
    content = str(result.get("content") or result.get("error") or "（无文本结果）").strip()
    if len(content) > 3000:
        content = content[:3000] + "\n…（已截断）"
    lines = [f"**任务**：{task[:500]}", f"**状态**：{status}"]
    if task_id:
        lines.append(f"**task**：{task_id}")
    run_id = result.get("run_id")
    if run_id:
        lines.append(f"**run**：{run_id}")
    return {
        "config": {"wide_screen_mode": True},
        "header": _header("✅ 已完成" if ok else f"❌ 未通过：{status}",
                          "green" if ok else "red"),
        "elements": [
            _div("\n".join(lines)),
            _div(content),
        ],
    }


def agent_approval_card(task: str, *, task_id: str, run_id: str,
                        pending: dict[str, Any]) -> dict[str, Any]:
    tool = str(pending.get("tool") or "unknown")
    approval_id = str(pending.get("approval_id") or "")
    args = json.dumps(pending.get("args") or {}, ensure_ascii=False, sort_keys=True)
    if len(args) > 1500:
        args = args[:1500] + "\n…（已截断）"
    elements = [
        _div(f"**任务**：{task[:500]}"),
        _div(f"**task**：{task_id}\n**run**：{run_id}"),
        _div(f"**要做的事**：`{tool}`\n**参数**：```{args}```"),
        _div("仅批准本次工具和参数；后续危险动作需要重新审批。"),
    ]
    if approval_id:
        elements.append({
            "tag": "action",
            "actions": [
                _button("继续", "primary", {
                    "kind": "agent_approval", "task_id": task_id, "run_id": run_id,
                    "approval_id": approval_id, "decision": "approved",
                }),
                _button("取消", "danger", {
                    "kind": "agent_approval", "task_id": task_id, "run_id": run_id,
                    "approval_id": approval_id, "decision": "denied",
                }),
            ],
        })
    return {
        "config": {"wide_screen_mode": True},
        "header": _header("Agent 危险动作待审批", "orange"),
        "elements": elements,
    }


def approval_resolved_card(title: str, lines: list[str],
                           *, template: str = "grey") -> dict[str, Any]:
    """审批卡处理后的只读结果卡；不再保留任何可点击按钮。"""
    return {
        "config": {"wide_screen_mode": True},
        "header": _header(title, template),
        "elements": [_div("\n".join(line for line in lines if line))],
    }


def agent_approval_resolved_card(task: str, *, task_id: str, run_id: str,
                                 decision: str, status: str,
                                 error: str = "") -> dict[str, Any]:
    approved = decision == "approved"
    if approved and status in ("queued", "running"):
        title, template = "✅ 已通过，执行中", "green"
        detail = "审批已通过，Agent 将继续执行；新的危险动作仍需单独审批。"
    elif approved and status == "succeeded":
        title, template = "✅ 已通过，任务已完成", "green"
        detail = "审批已通过，任务已完成。"
    elif approved and status == "cancelled":
        title, template = "⚠️ 审批未生效，任务已取消", "orange"
        detail = "审批提交后 M1 已取消任务，危险工具未执行。"
    elif approved:
        title, template = f"⚠️ 审批已通过，任务状态：{status}", "orange"
        detail = "审批已通过，任务进入终态；请查看结果卡或运行详情。"
    else:
        title, template = "⛔ 已拒绝", "red"
        detail = "审批已拒绝，危险工具未执行。"
    lines = [
        f"**任务**：{task[:500]}",
        f"**task**：{task_id}　**run**：{run_id}",
        detail,
    ]
    if error:
        lines.append(f"**错误**：{error[:500]}")
    return approval_resolved_card(title, lines, template=template)


def approval_card(run_id: str, approval_id: str, tool: str, task_title: str) -> dict[str, Any]:
    return {
        "config": {"wide_screen_mode": True},
        "header": _header("⚠️ 危险动作待审批", "orange"),
        "elements": [
            _div(f"**任务**：{task_title}"),
            _div(f"**要做的事**：`{tool}`"),
            _div(f"**run**：{run_id}"),
            {
                "tag": "action",
                "actions": [
                    _button("继续", "primary", {
                        "kind": "run_approval", "run_id": run_id,
                        "approval_id": approval_id, "decision": "approved",
                    }),
                    _button("取消", "danger", {
                        "kind": "run_approval", "run_id": run_id,
                        "approval_id": approval_id, "decision": "denied",
                    }),
                ],
            },
        ],
    }


def dispatch_approval_card(dispatch: Dispatch, reason: dict[str, Any]) -> dict[str, Any]:
    detail = reason.get("word") or reason.get("kind") or "需要人工确认"
    return {
        "config": {"wide_screen_mode": True},
        "header": _header("⚠️ 派活待确认", "orange"),
        "elements": [
            _div(f"**任务**：{dispatch.task_title()}"),
            _div(f"**触发原因**：{detail}"),
            {
                "tag": "action",
                "actions": [
                    _button("放行", "primary", {
                        "kind": "dispatch_approval", "dispatch_id": dispatch.dispatch_id,
                        "decision": "approved",
                    }),
                    _button("拒绝", "danger", {
                        "kind": "dispatch_approval", "dispatch_id": dispatch.dispatch_id,
                        "decision": "denied",
                    }),
                ],
            },
        ],
    }


def result_card(run: dict[str, Any], evidence: dict[str, Any]) -> dict[str, Any]:
    status = str(run.get("status", "unknown"))
    ok = status == "succeeded"
    spent = int((run.get("budget") or {}).get("spent", 0))
    header = _header("✅ 已完成" if ok else f"❌ 未通过：{status}", "green" if ok else "red")
    changes = evidence.get("changes") or []
    tests = evidence.get("tests") or {}
    lines = [
        f"**改了啥**：{len(changes)} 个文件" + (f"（{', '.join(changes[:3])}）" if changes else ""),
        f"**跑了啥检查**：{tests.get('summary', '未记录')}",
        f"**花了多少**：${spent / 1_000_000:.4f}",
        f"**run**：{run.get('run_id')}",
    ]
    return {
        "config": {"wide_screen_mode": True},
        "header": header,
        "elements": [_div("\n".join(lines))],
    }


def alert_card(run_id: str | None, reason: str, detail: str = "") -> dict[str, Any]:
    lines = [f"**原因**：{reason}"]
    if detail:
        lines.append(f"**详情**：{detail}")
    if run_id:
        lines.append(f"**run**：{run_id}")
    return {
        "config": {"wide_screen_mode": True},
        "header": _header("🚨 异常提醒", "red"),
        "elements": [_div("\n".join(lines))],
    }


def daily_card(metrics: dict[str, Any], handoff: dict[str, Any],
               when: datetime | None = None) -> dict[str, Any]:
    when = when or datetime.now(CST)
    cost = int(metrics.get("cost_micro_usd", 0))
    reject_rate = float(metrics.get("reject_rate", 0.0))
    return {
        "config": {"wide_screen_mode": True},
        "header": _header(f"📊 日报 {when.date().isoformat()}", "turquoise"),
        "elements": [
            _div(
                f"**任务数**：{metrics.get('runs', 0)}\n"
                f"**花费**：${cost / 1_000_000:.4f}\n"
                f"**打回率**：{reject_rate:.2%}\n"
                f"**交接回执**：{handoff.get('results', 0)}"
            )
        ],
    }
