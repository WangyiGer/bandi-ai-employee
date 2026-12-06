"""飞书网关：长连接事件 -> 去重 -> 派单 -> 治理闸 -> 队列 / 卡片。"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from typing import Any

from ..dispatch.models import Dispatch, from_text
from ..dispatch.queue import FileDispatchQueue
from ..errors import NotWiredError
from ..governance.gate import GovernanceGate
from . import cards
from .dedup import EventDedup
from .outbox import CardOutbox

CST = timezone(timedelta(hours=8))


class FeishuGateway:
    def __init__(self, queue: FileDispatchQueue, gate: GovernanceGate,
                 dedup: EventDedup, outbox: CardOutbox, *, client=None, scheduler=None,
                 agent_runner=None, agent_provider=None, agent_model: str = "qwen3:4b",
                 agent_base_url: str = "http://127.0.0.1:11434/v1",
                 agent_max_turns: int = 12):
        self.queue = queue
        self.gate = gate
        self.dedup = dedup
        self.outbox = outbox
        self.client = client
        self.scheduler = scheduler
        self.agent_runner = agent_runner
        self.agent_provider = agent_provider
        self.agent_model = agent_model
        self.agent_base_url = agent_base_url
        self.agent_max_turns = agent_max_turns

    def enable_agent(self, *, agent_runner, agent_provider, agent_model: str,
                     agent_base_url: str, agent_max_turns: int = 12) -> None:
        self.agent_runner = agent_runner
        self.agent_provider = agent_provider
        self.agent_model = agent_model
        self.agent_base_url = agent_base_url
        self.agent_max_turns = agent_max_turns

    def handle_message_event(self, event: dict[str, Any]) -> dict[str, Any]:
        header = event.get("header") or {}
        event_id = str(header.get("event_id") or event.get("event_id") or "")
        event_type = str(header.get("event_type") or "")
        if event_type and event_type != "im.message.receive_v1":
            return {"ignored": True, "event_type": event_type}
        if not event_id:
            return {"error": "missing_event_id"}
        if self.dedup.seen(event_id):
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
            self.dedup.mark(event_id, event_type=event_type or "im.message.receive_v1")
            return {"dup": False, "error": "empty_text"}

        # 普通文本走真实 Agent（只读）；要派单/审批时显式加“派单:”前缀。
        if self.agent_runner is not None and not text.startswith(("派单:", "执行:")):
            self.dedup.mark(event_id, event_type=event_type or "im.message.receive_v1")
            self.outbox.send(chat_id, cards.agent_accepted_card(text), card_type="agent_accepted")
            threading.Thread(target=self._run_agent, args=(chat_id, text),
                             name=f"feishu-agent-{event_id[:12]}", daemon=True).start()
            return {"dup": False, "mode": "agent", "accepted": True, "event_id": event_id}

        dispatch = from_text(text, source="feishu", requester=requester,
                             now=datetime.now(CST))
        decision = self.gate.can_start_run(dispatch)
        if not decision.allowed:
            if decision.need_card:
                self.queue.submit(dispatch, status="awaiting_approval")
                self.outbox.send(chat_id, cards.dispatch_approval_card(dispatch, decision.reason),
                                 card_type="approval")
                self.dedup.mark(event_id, event_type=event_type or "im.message.receive_v1",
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
            self.dedup.mark(event_id, event_type=event_type or "im.message.receive_v1")
            return {"dup": False, "allowed": False, "reason": decision.reason}

        payload = self.queue.submit(dispatch)
        position = self.queue.position(dispatch.dispatch_id)
        self.outbox.send(chat_id, cards.confirm_card(dispatch, position), card_type="confirm")
        self.dedup.mark(event_id, event_type=event_type or "im.message.receive_v1",
                        dispatch_id=dispatch.dispatch_id)
        return {
            "dup": False,
            "allowed": True,
            "dispatch_id": dispatch.dispatch_id,
            "card": "confirm",
            "queue": {"position": position, "priority": dispatch.priority},
            "run_id": (payload.get("_queue") or {}).get("run_id"),
        }

    def _run_agent(self, chat_id: str, text: str) -> None:
        try:
            result = self.agent_runner(
                task=text, model=self.agent_model, base_url=self.agent_base_url,
                m1_mode="http", write=False, dangerous=False,
                max_turns=self.agent_max_turns, client=self.client,
                provider=self.agent_provider,
            )
            self.outbox.send(chat_id, cards.agent_result_card(text, result),
                             card_type="agent_result")
        except Exception as exc:  # noqa: BLE001 - Agent 失败不能打断长连接
            self.outbox.send(chat_id, cards.alert_card(
                None, "Agent 执行失败", f"{type(exc).__name__}: {exc}"[:300]),
                card_type="alert")

    def handle_card_action(self, event: dict[str, Any]) -> dict[str, Any]:
        event_id = str((event.get("header") or {}).get("event_id") or event.get("event_id") or "")
        if event_id and self.dedup.seen(f"card:{event_id}"):
            return {"dup": True, "event_id": event_id, "toast": "重复操作已忽略"}
        value = ((event.get("action") or {}).get("value") or {})
        operator = str((event.get("operator") or {}).get("open_id") or "unknown")
        kind = value.get("kind")
        if kind == "dispatch_approval":
            dispatch_id = str(value.get("dispatch_id") or "")
            decision = str(value.get("decision") or "")
            result = self._resolve_dispatch(dispatch_id, decision, operator)
        elif kind == "run_approval":
            result = self._resolve_run(value, operator, event_id)
        else:
            return {"error": "unknown_action_kind", "kind": kind}
        if event_id and not result.get("error"):
            self.dedup.mark(f"card:{event_id}", event_type="card.action.trigger")
        return result

    def _resolve_dispatch(self, dispatch_id: str, decision: str, operator: str) -> dict[str, Any]:
        if decision == "approved":
            self.gate.store.grant(dispatch_id)
            self.queue.release(dispatch_id)
            if self.scheduler is not None:
                self.scheduler.tick()
            return {"dispatch_id": dispatch_id, "decision": "approved", "toast": "已放行派活"}
        if decision == "denied":
            self.queue.mark_dead(dispatch_id, f"dispatch denied by {operator}")
            return {"dispatch_id": dispatch_id, "decision": "denied", "toast": "已拒绝派活"}
        return {"error": "invalid_decision"}

    def _resolve_run(self, value: dict[str, Any], operator: str, event_id: str) -> dict[str, Any]:
        if self.client is None:
            raise NotWiredError("gateway has no M1 client for approval resolution")
        run_id = str(value.get("run_id") or "")
        approval_id = str(value.get("approval_id") or "")
        decision = str(value.get("decision") or "")
        if decision not in ("approved", "denied"):
            return {"error": "invalid_decision"}
        response = self.client.resolve_approval(
            run_id, approval_id, decision, operator, f"card-{event_id or approval_id}"
        )
        if self.scheduler is not None:
            self.scheduler.on_approval_resolved(run_id, approval_id, decision, operator)
        return {
            "run_id": run_id,
            "decision": decision,
            "run_status": response.get("run_status"),
            "side_effects": response.get("side_effects"),
            "toast": (response.get("card") or {}).get("toast"),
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
