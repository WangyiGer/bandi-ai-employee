"""飞书发送通道：Fake 用于本地闭环；Lark 长连接按需懒加载，未接线明确报错。"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..errors import NotWiredError


class TransportError(RuntimeError):
    pass


class CardTransport(Protocol):
    def send_card(self, receive_id: str, card: dict[str, Any]) -> dict[str, Any]:
        ...


@dataclass
class FakeTransport:
    fail_times: int = 0
    sent: list[dict[str, Any]] = field(default_factory=list)
    _calls: int = 0

    def send_card(self, receive_id: str, card: dict[str, Any]) -> dict[str, Any]:
        self._calls += 1
        if self._calls <= self.fail_times:
            raise TransportError("fake transport failure")
        message_id = f"om_fake_{len(self.sent) + 1:04d}"
        self.sent.append({"receive_id": receive_id, "card": card, "message_id": message_id})
        return {"code": 0, "msg": "success", "data": {"message_id": message_id}}


class TokenCache:
    """tenant_access_token 只在内存缓存，绝不落盘。"""

    def __init__(self):
        self._token: str | None = None
        self._expires_at = 0.0

    def get(self) -> str | None:
        if self._token and time.time() < self._expires_at:
            return self._token
        return None

    def set(self, token: str, ttl_seconds: int = 3600) -> None:
        self._token = token
        self._expires_at = time.time() + ttl_seconds


class LarkTransport:
    """真实飞书发送适配器。未安装 lark-oapi 或缺凭据时明确 NotWiredError。"""

    def __init__(self, app_id: str | None = None, app_secret: str | None = None):
        self.app_id = app_id or os.environ.get("FEISHU_APP_ID")
        self.app_secret = app_secret or os.environ.get("FEISHU_APP_SECRET")
        if not self.app_id or not self.app_secret:
            raise NotWiredError("FEISHU_APP_ID / FEISHU_APP_SECRET are not configured")
        try:
            import lark_oapi as lark  # type: ignore
        except ImportError as exc:
            raise NotWiredError("lark-oapi is not installed; real Feishu delivery not wired") from exc
        self._lark = lark
        self._client = lark.Client.builder().app_id(self.app_id).app_secret(self.app_secret).build()
        self.tokens = TokenCache()

    def send_card(self, receive_id: str, card: dict[str, Any]) -> dict[str, Any]:
        # 具体 SDK 调用按 lark-oapi 版本适配；本地闭环不走到这里。
        raise NotWiredError("LarkTransport.send_card is not wired in this restoration")
