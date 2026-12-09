"""飞书网关：长连接事件 -> 去重 -> 派单 -> 治理闸 -> 队列 / 卡片。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from ..dispatch.models import Dispatch, from_text
from ..dispatch.queue import FileDispatchQueue
from ..errors import ConflictError, NotWiredError
from ..governance.gate import GovernanceGate
from . import cards
from .dedup import EventDedup
from .outbox import CardOutbox

CST = timezone(timedelta(hours=8))


class FeishuGateway:
    def __init__(self, queue: FileDispatchQueue, gate: GovernanceGate,
                 dedup: EventDedup, outbox: CardOutbox, *, client=None, scheduler=None,
                 agent_service=None, agent_operator_allowlist: set[str] | None = None):
        self.queue = queue
        self.gate = gate
        self.dedup = dedup
        self.outbox = outbox
        self.client = client
        self.scheduler = scheduler
        self.agent_service = agent_service
        self.agent_operator_allowlist = set(agent_operator_allowlist or set())

    def enable_agent(self, *, agent_service, operator_allowlist: set[str] | None = None) -> None:
        self.agent_service = agent_service
        self.agent_operator_allowlist = set(operator_allowlist or set())
        self.agent_service.on_update = self._on_agent_task_update

    def handle_message_event(self, event: dict[str, Any]) -> dict[str, Any]:
        header = event.get("header") or {}
        event_id = str(header.get("event_id") or event.get("event_id") or "")
        event_type = str(header.get("event_type") or "")
        if event_type and event_type != "im.message.receive_v1":
            return {"ignored": True, "event_type": event_type}
        if not event_id:
            return {"error": "missing_event_id"}
        if not self.dedup.claim(event_id):
            return {"dup": True, "event_id": event_id}

        body = event.get("event") or {}
        message = body.get("message") or {}
        sender = body.get("sender") or {}
        requester = str((sender.get("sender_id") or {}).get("open_id") or "unknown")
        chat_id = str(message.get("chat_id") or "")
        text = self._extract_text(message.get("content"))
        if not text:
            self.outbox.send(chat_id, cards.alert_card(None, "收到空消息", "只支持文本派活"),
                             card_type="alert")
            self.dedup.commit(event_id, event_type=event_type or "im.message.receive_v1")
            return {"dup": False, "error": "empty_text"}

        is_dispatch = text.startswith(("派单:", "执行:"))
        if not is_dispatch and text.startswith("权限:") and self.agent_service is None:
            self.dedup.commit(event_id, event_type=event_type or "im.message.receive_v1")
            self.outbox.send(chat_id, cards.alert_card(None, "Agent 未配置", "权限任务不会转入派单队列"),
                             card_type="alert")
            return {"dup": False, "error": "agent_not_configured", "event_id": event_id}

        # 普通文本走真实 Agent；权限仅对当前消息生效，原派单路径保持不变。
        if self.agent_service is not None and not is_dispatch:
            try:
                task_text, write, dangerous = self._parse_agent_request(text)
            except ValueError as exc:
                self.dedup.commit(event_id, event_type=event_type or "im.message.receive_v1")
                self.outbox.send(chat_id, cards.alert_card(None, "权限格式不正确", str(exc)),
                                 card_type="alert")
                return {"dup": False, "error": "invalid_agent_permission", "event_id": event_id}
            if (write or dangerous) and not self._agent_operator_allowed(requester):
                self.dedup.commit(event_id, event_type=event_type or "im.message.receive_v1")
                self.outbox.send(chat_id, cards.alert_card(None, "无权限提交写/危险任务",
                                                       "仅白名单操作者可显式提升单任务权限"),
                                 card_type="alert")
                return {"dup": False, "error": "agent_permission_denied", "event_id": event_id}
            try:
                record = self.agent_service.submit(
                    task_text, write=write, dangerous=dangerous,
                    context={"channel": "feishu", "chat_id": chat_id,
                             "requester": requester, "event_id": event_id},
                )
            except ValueError as exc:
                self.dedup.commit(event_id, event_type=event_type or "im.message.receive_v1")
                self.outbox.send(chat_id, cards.alert_card(None, "Agent 任务无效", str(exc)),
                                 card_type="alert")
                return {"dup": False, "error": "invalid_agent_task", "event_id": event_id}
            except Exception:
                self.dedup.release(event_id)
                raise
            self.dedup.commit(event_id, event_type=event_type or "im.message.receive_v1")
            return {"dup": False, "mode": "agent", "accepted": True,
                    "task_id": record["id"], "event_id": event_id}

        dispatch = from_text(text, source="feishu", requester=requester,
                             now=datetime.now(CST))
        decision = self.gate.can_start_run(dispatch)
        if not decision.allowed:
            if decision.need_card:
                self.queue.submit(dispatch, status="awaiting_approval")
                self.outbox.send(chat_id, cards.dispatch_approval_card(dispatch, decision.reason),
                                 card_type="approval")
                self.dedup.commit(event_id, event_type=event_type or "im.message.receive_v1",
                                dispatch_id=dispatch.dispatch_id)
                return {
                    "dup": False,
                    "allowed": False,
                    "need_card": True,
                    "dispatch_id": dispatch.dispatch_id,
                    "reason": decision.reason,
                }
            self.outbox.send(chat_id, cards.alert_card(None, "治理闸拒绝开工",
                                                       str(decision.reason.get("kind"))),
                             card_type="alert")
            self.dedup.commit(event_id, event_type=event_type or "im.message.receive_v1")
            return {"dup": False, "allowed": False, "reason": decision.reason}

        payload = self.queue.submit(dispatch)
        position = self.queue.position(dispatch.dispatch_id)
        self.outbox.send(chat_id, cards.confirm_card(dispatch, position), card_type="confirm")
        self.dedup.commit(event_id, event_type=event_type or "im.message.receive_v1",
                        dispatch_id=dispatch.dispatch_id)
        return {
            "dup": False,
            "allowed": True,
            "dispatch_id": dispatch.dispatch_id,
            "card": "confirm",
            "queue": {"position": position, "priority": dispatch.priority},
            "run_id": (payload.get("_queue") or {}).get("run_id"),
        }

    @staticmethod
    def _parse_agent_request(text: str) -> tuple[str, bool, bool]:
        """解析单任务权限前缀；未带前缀时保持只读。

        兼容两套写法：
        - 显式权限：权限:写 / 权限:危险 / 权限:写+危险
        - 快捷别名：改: / 写: / 危险: / 改+危险:
        """
        if text.startswith("权限:"):
            parts = text.split(maxsplit=1)
            permission = parts[0]
            task_text = parts[1].strip() if len(parts) == 2 else ""
            modes = {
                "权限:写": (True, False),
                "权限:危险": (False, True),
                "权限:写+危险": (True, True),
            }
            if permission not in modes or not task_text:
                raise ValueError(
                    "用法：权限:写 <任务>、权限:危险 <任务> 或 权限:写+危险 <任务>"
                )
            write, dangerous = modes[permission]
            return task_text, write, dangerous

        aliases = (
            ("改+危险:", True, True),
            ("改:", True, False),
            ("写:", True, False),
            ("危险:", False, True),
        )
        for prefix, write, dangerous in aliases:
            if text.startswith(prefix):
                task_text = text[len(prefix):].strip()
                if not task_text:
                    raise ValueError(
                        "用法：改: <任务>、危险: <任务> 或 改+危险: <任务>"
                    )
                return task_text, write, dangerous
        return text, False, False

    def _agent_operator_allowed(self, open_id: str) -> bool:
        return bool(self.agent_operator_allowlist and open_id in self.agent_operator_allowlist)

    def _on_agent_task_update(self, record: dict[str, Any]) -> None:
        context = record.get("context") or {}
        chat_id = str(context.get("chat_id") or "")
        if context.get("channel") != "feishu" or not chat_id:
            return
        status = str(record.get("status") or "")
        result = record.get("result") or {}
        run_id = str(record.get("run_id") or result.get("run_id") or "")
        if status == "queued":
            card = cards.agent_accepted_card(
                record["task"], task_id=record["id"],
                write=record["write"], dangerous=record["dangerous"],
            )
            card_type = "agent_accepted"
        elif status == "waiting_approval":
            card = cards.agent_approval_card(
                record["task"], task_id=record["id"], run_id=run_id,
                pending=result.get("pending") or {},
            )
            card_type = "agent_approval"
        elif status in {"succeeded", "failed", "cancelled", "outcome_unknown", "degraded", "error"}:
            output = dict(result)
            output["status"] = status
            output["run_id"] = run_id or None
            if record.get("error"):
                output["error"] = record["error"]
            card = cards.agent_result_card(record["task"], output, task_id=record["id"])
            card_type = "agent_result"
        else:
            return
        self.outbox.send(chat_id, card, card_type=card_type, run_id=run_id or None)

    def handle_card_action(self, event: dict[str, Any]) -> dict[str, Any]:
        event_id = str((event.get("header") or {}).get("event_id") or event.get("event_id") or "")
        if event_id and not self.dedup.claim(f"card:{event_id}"):
            return {"dup": True, "event_id": event_id, "toast": "重复操作已忽略"}
        value = ((event.get("action") or {}).get("value") or {})
        if not isinstance(value, dict):
            if event_id:
                self.dedup.release(f"card:{event_id}")
            return {"error": "invalid_action_value"}
        operator = str((event.get("operator") or {}).get("open_id") or "unknown")
        kind = value.get("kind")
        try:
            if kind == "dispatch_approval":
                dispatch_id = str(value.get("dispatch_id") or "")
                decision = str(value.get("decision") or "")
                result = self._resolve_dispatch(dispatch_id, decision, operator)
            elif kind == "run_approval":
                result = self._resolve_run(value, operator, event_id)
            elif kind == "agent_approval":
                result = self._resolve_agent(value, operator)
            else:
                if event_id:
                    self.dedup.release(f"card:{event_id}")
                return {"error": "unknown_action_kind", "kind": kind}
        except Exception:
            if event_id:
                self.dedup.release(f"card:{event_id}")
            raise
        if event_id:
            if result.get("error"):
                self.dedup.release(f"card:{event_id}")
            else:
                self.dedup.commit(f"card:{event_id}", event_type="card.action.trigger")
        return result

    def _resolve_agent(self, value: dict[str, Any], operator: str) -> dict[str, Any]:
        if self.agent_service is None:
            return {"error": "agent_not_configured"}
        if not self._agent_operator_allowed(operator):
            return {"error": "agent_operator_denied", "toast": "无权限操作 Agent 审批"}
        task_id = str(value.get("task_id") or "")
        run_id = str(value.get("run_id") or "")
        approval_id = str(value.get("approval_id") or "")
        decision = str(value.get("decision") or "")
        if not task_id or not run_id or not approval_id:
            return {"error": "missing_agent_approval_fields"}
        if decision not in ("approved", "denied"):
            return {"error": "invalid_decision"}
        try:
            record = self.agent_service.get(task_id)
        except KeyError:
            return {"error": "agent_task_not_found"}
        if (record.get("context") or {}).get("channel") != "feishu":
            return {"error": "agent_task_source_mismatch"}
        if record["status"] != "waiting_approval":
            return {"task_id": task_id, "decision": decision,
                    "run_status": record["status"], "toast": "审批已处理，无需重复操作",
                    "card": cards.approval_resolved_card(
                        "审批已处理", [
                            f"**task**：{task_id}",
                            f"**当前状态**：{record['status']}",
                            "这张审批卡已失效，无需再次操作。",
                        ])}
        result = record.get("result") or {}
        pending = result.get("pending") or {}
        current_run_id = str(record.get("run_id") or result.get("run_id") or "")
        current_approval_id = str(pending.get("approval_id") or "")
        if run_id != current_run_id or approval_id != current_approval_id:
            return {"error": "stale_agent_approval", "toast": "审批卡已过期，请使用最新卡片",
                    "card": cards.approval_resolved_card(
                        "⚠️ 审批卡已过期", [
                            f"**task**：{task_id}",
                            f"**run**：{run_id}",
                            "这张卡对应的危险动作已变化，请使用最新审批卡。",
                        ], template="orange")}
        try:
            updated = self.agent_service.approve(
                task_id, "approved" if decision == "approved" else "rejected",
                operator=operator, expected_run_id=run_id, expected_approval_id=approval_id,
            )
        except ValueError as exc:
            message = str(exc)
            if "already being processed" in message:
                return {"task_id": task_id, "decision": decision, "toast": "审批处理中，请勿重复点击"}
            current = self.agent_service.get(task_id)
            if current["status"] != "waiting_approval":
                return {"task_id": task_id, "decision": decision,
                        "run_status": current["status"], "toast": "审批已处理，无需重复操作",
                        "card": cards.approval_resolved_card(
                            "审批已处理", [
                                f"**task**：{task_id}",
                                f"**当前状态**：{current['status']}",
                                "这张审批卡已失效，无需再次操作。",
                            ])}
            if "does not match" in message:
                return {"error": "stale_agent_approval", "toast": "审批卡已过期，请使用最新卡片",
                        "card": cards.approval_resolved_card(
                            "⚠️ 审批卡已过期", [
                                f"**task**：{task_id}",
                                f"**run**：{run_id}",
                                "这张卡对应的危险动作已变化，请使用最新审批卡。",
                            ], template="orange")}
            return {"error": "agent_approval_failed", "detail": message}
        toast = ("已通过，Agent 继续执行" if updated["status"] == "running"
                 else f"审批已处理，任务状态：{updated['status']}")
        return {"task_id": task_id, "run_id": run_id, "decision": decision,
                "run_status": updated["status"], "toast": toast,
                "card": cards.agent_approval_resolved_card(
                    record["task"], task_id=task_id, run_id=run_id,
                    decision=decision, status=updated["status"],
                    error=str(updated.get("error") or ""),
                )}

    def _resolve_dispatch(self, dispatch_id: str, decision: str, operator: str) -> dict[str, Any]:
        if decision == "approved":
            self.gate.store.grant(dispatch_id)
            self.queue.release(dispatch_id)
            if self.scheduler is not None:
                self.scheduler.tick()
            return {"dispatch_id": dispatch_id, "decision": "approved", "toast": "已放行派活",
                    "card": cards.approval_resolved_card(
                        "✅ 已放行派活", [
                            f"**派单号**：{dispatch_id}",
                            "任务已进入执行队列。",
                        ], template="green")}
        if decision == "denied":
            self.queue.mark_dead(dispatch_id, f"dispatch denied by {operator}")
            return {"dispatch_id": dispatch_id, "decision": "denied", "toast": "已拒绝派活",
                    "card": cards.approval_resolved_card(
                        "⛔ 已拒绝派活", [
                            f"**派单号**：{dispatch_id}",
                            "任务不会执行。",
                        ], template="red")}
        return {"error": "invalid_decision"}

    def _resolve_run(self, value: dict[str, Any], operator: str, event_id: str) -> dict[str, Any]:
        if self.client is None:
            raise NotWiredError("gateway has no M1 client for approval resolution")
        run_id = str(value.get("run_id") or "")
        approval_id = str(value.get("approval_id") or "")
        decision = str(value.get("decision") or "")
        if decision not in ("approved", "denied"):
            return {"error": "invalid_decision"}
        try:
            response = self.client.resolve_approval(
                run_id, approval_id, decision, operator, f"card-{event_id or approval_id}"
            )
        except ConflictError as exc:
            if exc.code != "approval_expired":
                raise
            return {
                "run_id": run_id,
                "decision": decision,
                "run_status": "cancelled",
                "error": "approval_expired",
                "toast": "审批已过期，危险动作未执行",
                "card": cards.approval_resolved_card(
                    "⚠️ 审批已过期", [
                        f"**run**：{run_id}",
                        "危险动作未执行，任务已取消。",
                    ], template="orange",
                ),
            }
        if self.scheduler is not None:
            self.scheduler.on_approval_resolved(run_id, approval_id, decision, operator)
        run_status = response.get("run_status")
        side_effects = response.get("side_effects")
        approved = decision == "approved"
        lines = [
            f"**run**：{run_id}",
            f"**状态**：{run_status or 'unknown'}",
            f"**副作用**：{side_effects if side_effects is not None else '未记录'}",
        ]
        return {
            "run_id": run_id,
            "decision": decision,
            "run_status": run_status,
            "side_effects": side_effects,
            "toast": (response.get("card") or {}).get("toast"),
            "card": cards.approval_resolved_card(
                "✅ 已通过" if approved else "⛔ 已拒绝",
                lines, template="green" if approved else "red",
            ),
        }

    @staticmethod
    def _extract_text(content: Any) -> str:
        if isinstance(content, dict):
            return str(content.get("text") or "").strip()
        if isinstance(content, str) and content.strip():
            try:
                parsed = json.loads(content)
            except json.JSONDecodeError:
                return content.strip()
            if isinstance(parsed, dict):
                return str(parsed.get("text") or "").strip()
        return ""

    def run_long_connection(self) -> None:
        transport = getattr(self.outbox, "transport", None)
        runner = getattr(transport, "run_long_connection", None)
        if callable(runner):
            runner(self)
            return
        raise NotWiredError(
            "lark-oapi long connection is not wired in this restoration; "
            "use handle_message_event() with captured events"
        )
