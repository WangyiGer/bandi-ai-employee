"""飞书长连接适配：SDK 事件 -> 网关字典；回调 -> SDK 响应。

只在真实 `LarkTransport` 路径使用；单元测试可注入 fake lark/网关。
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


class LarkLongConnection:
    def __init__(self, *, app_id: str, app_secret: str, gateway, lark_module: Any,
                 domain: str = "https://open.feishu.cn", encrypt_key: str = "",
                 verification_token: str = "", operator_allowlist: set[str] | None = None,
                 log_level: Any = None, inbound_path: str | Path | None = None):
        self.app_id = app_id
        self.app_secret = app_secret
        self.gateway = gateway
        self.lark = lark_module
        self.domain = domain
        self.encrypt_key = encrypt_key
        self.verification_token = verification_token
        self.operator_allowlist = {item for item in (operator_allowlist or set()) if item}
        self.log_level = log_level
        self.inbound_path = Path(inbound_path) if inbound_path else None

    # ---------- 事件转换 ----------

    def message_event_to_dict(self, event: Any) -> dict[str, Any]:
        header = _get(event, "header")
        body = _get(event, "event")
        sender = _get(body, "sender")
        sender_id = _get(sender, "sender_id")
        message = _get(body, "message")
        return {
            "schema": _get(event, "schema", "2.0") or "2.0",
            "header": {
                "event_id": _get(header, "event_id", "") or "",
                "event_type": _get(header, "event_type", "im.message.receive_v1") or "im.message.receive_v1",
            },
            "event": {
                "sender": {
                    "sender_id": {
                        "open_id": _get(sender_id, "open_id", "unknown") or "unknown",
                    },
                    "sender_type": _get(sender, "sender_type", "") or "",
                },
                "message": {
                    "chat_id": _get(message, "chat_id", "") or "",
                    "message_type": _get(message, "message_type", "text") or "text",
                    "content": _get(message, "content", "") or "",
                },
            },
        }

    def card_event_to_dict(self, event: Any) -> dict[str, Any]:
        header = _get(event, "header")
        body = _get(event, "event")
        operator = _get(body, "operator")
        action = _get(body, "action")
        value = _get(action, "value", {}) or {}
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except json.JSONDecodeError:
                value = {}
        if not isinstance(value, dict):
            value = {}
        event_id = (_get(header, "event_id", "") or _get(event, "uuid", "")
                    or _get(body, "token", "") or "card-event")
        return {
            "header": {"event_id": str(event_id)},
            "operator": {"open_id": _get(operator, "open_id", "unknown") or "unknown"},
            "action": {"value": value},
        }

    # ---------- 回调 ----------

    def _allowed(self, open_id: str) -> bool:
        return not self.operator_allowlist or open_id in self.operator_allowlist

    def _record_inbound(self, payload: dict[str, Any], *, allowed: bool) -> None:
        """记录最近一条入站消息：UAT 时用来判断卡片链路卡在哪一段。"""
        if self.inbound_path is None:
            return
        try:
            previous: dict[str, Any] = {}
            if self.inbound_path.exists():
                previous = json.loads(self.inbound_path.read_text(encoding="utf-8")) or {}
                if not isinstance(previous, dict):
                    previous = {}
            event = payload.get("event") or {}
            message = event.get("message") or {}
            sender = (event.get("sender") or {}).get("sender_id") or {}
            record = {
                "ts": time.time(),
                "total": int(previous.get("total") or 0) + 1,
                "event_id": (payload.get("header") or {}).get("event_id", ""),
                "chat_id": message.get("chat_id", ""),
                "sender_open_id": sender.get("open_id", ""),
                "allowed": bool(allowed),
            }
            self.inbound_path.parent.mkdir(parents=True, exist_ok=True)
            self.inbound_path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        except (OSError, ValueError):
            logger.warning("cannot record inbound state: %s", self.inbound_path)

    def _on_message(self, event: Any) -> None:
        payload = self.message_event_to_dict(event)
        sender = payload["event"]["sender"]
        open_id = sender["sender_id"]["open_id"]
        if sender.get("sender_type") == "app":
            return
        allowed = self._allowed(open_id)
        self._record_inbound(payload, allowed=allowed)
        if not allowed:
            logger.warning("feishu message ignored: sender %s not in allowlist", open_id)
            return
        try:
            self.gateway.handle_message_event(payload)
        except Exception:  # noqa: BLE001 - 单条事件不能打断长连接
            logger.exception("feishu message handling failed: event_id=%s",
                             payload["header"].get("event_id"))

    def _on_card(self, event: Any):
        payload = self.card_event_to_dict(event)
        open_id = payload["operator"]["open_id"]
        if not self._allowed(open_id):
            logger.warning("feishu card ignored: operator %s not in allowlist", open_id)
            return self._card_response("无权限操作", ok=False)
        try:
            result = self.gateway.handle_card_action(payload)
            toast = result.get("toast") or result.get("error") or "已处理"
            card = result.get("card")
            return self._card_response(
                str(toast), ok=not result.get("error"),
                card=card if isinstance(card, dict) and card else None,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("feishu card handling failed: event_id=%s",
                             payload["header"].get("event_id"))
            return self._card_response(f"处理失败：{type(exc).__name__}", ok=False)

    def _card_response(self, toast: str, *, ok: bool = True, card: dict | None = None):
        body: dict[str, Any] = {
            "toast": {"type": "success" if ok else "error", "content": toast},
        }
        if card:
            body["card"] = {"type": "raw", "data": card}
        try:
            from lark_oapi.event.callback.model.p2_card_action_trigger import (
                P2CardActionTriggerResponse,
            )
            return P2CardActionTriggerResponse(body)
        except Exception:  # pragma: no cover - 仅 fake lark 测试
            return body

    # ---------- 启动 ----------

    def build_handler(self):
        builder = self.lark.EventDispatcherHandler.builder(
            self.encrypt_key, self.verification_token)
        builder.register_p2_im_message_receive_v1(self._on_message)
        builder.register_p2_card_action_trigger(self._on_card)
        return builder.build()

    def run(self) -> None:
        handler = self.build_handler()
        kwargs = {
            "app_id": self.app_id,
            "app_secret": self.app_secret,
            "event_handler": handler,
            "domain": self.domain,
            "auto_reconnect": True,
        }
        if self.log_level is not None:
            kwargs["log_level"] = self.log_level
        client = self.lark.ws.Client(**kwargs)
        logger.info("feishu long connection starting: app_id=%s domain=%s", self.app_id, self.domain)
        client.start()
