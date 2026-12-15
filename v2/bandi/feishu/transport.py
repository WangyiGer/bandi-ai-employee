"""飞书发送通道：Fake 用于本地闭环；Lark 真实适配使用 lark-oapi。"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

from .. import config
from ..errors import NotWiredError

logger = logging.getLogger(__name__)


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
    """真实飞书发送适配器。

    `client` / `lark_module` 可注入，便于不联网的单元测试；生产不传，走 SDK 默认 client。
    没有凭据或缺 SDK 时抛 `NotWiredError`，绝不假装发送成功。
    """

    def __init__(self, app_id: str | None = None, app_secret: str | None = None, *,
                 domain: str | None = None, lark_module: Any = None, client: Any = None,
                 receive_id_type: str | None = None):
        self.app_id = app_id or config.FEISHU_APP_ID or os.environ.get("FEISHU_APP_ID")
        self.app_secret = app_secret or config.FEISHU_APP_SECRET or os.environ.get("FEISHU_APP_SECRET")
        if not self.app_id or not self.app_secret:
            raise NotWiredError("FEISHU_APP_ID / FEISHU_APP_SECRET are not configured")
        if lark_module is None:
            try:
                import lark_oapi as lark_module  # type: ignore
            except ImportError as exc:
                raise NotWiredError("lark-oapi is not installed; real Feishu delivery not wired") from exc
        self._lark = lark_module
        self.domain = domain or config.FEISHU_DOMAIN
        self.receive_id_type = receive_id_type or config.FEISHU_RECEIVE_ID_TYPE
        self.tokens = TokenCache()
        if client is not None:
            self._client = client
        else:
            self._client = (
                self._lark.Client.builder()
                .app_id(self.app_id)
                .app_secret(self.app_secret)
                .log_level(self._log_level())
                .build()
            )

    def _log_level(self):
        name = str(config.FEISHU_LOG_LEVEL or "INFO").upper()
        return getattr(self._lark.LogLevel, name, self._lark.LogLevel.INFO)

    def _receive_type(self, receive_id: str) -> str:
        if self.receive_id_type:
            return self.receive_id_type
        if receive_id.startswith("ou_"):
            return "open_id"
        if receive_id.startswith("oc_"):
            return "chat_id"
        if receive_id.startswith("on_"):
            return "union_id"
        return "chat_id"

    def send_card(self, receive_id: str, card: dict[str, Any]) -> dict[str, Any]:
        if not receive_id:
            raise TransportError("feishu receive_id is empty")
        content = json.dumps(card, ensure_ascii=False, separators=(",", ":"))
        try:
            im_v1 = self._lark.api.im.v1
            body = (
                im_v1.CreateMessageRequestBody.builder()
                .receive_id(receive_id)
                .msg_type("interactive")
                .content(content)
                .build()
            )
            request = (
                im_v1.CreateMessageRequest.builder()
                .receive_id_type(self._receive_type(receive_id))
                .request_body(body)
                .build()
            )
            response = self._client.im.v1.message.create(request)
        except Exception as exc:  # noqa: BLE001 - 统一变成可重试的传输错误
            raise TransportError(f"feishu send failed: {type(exc).__name__}") from exc

        if hasattr(response, "success") and not response.success():
            code = getattr(response, "code", None)
            msg = getattr(response, "msg", "") or getattr(response, "message", "")
            request_id = getattr(response, "request_id", "") or ""
            raise TransportError(f"feishu send rejected code={code} msg={msg} request_id={request_id}")
        data = getattr(response, "data", None)
        message_id = getattr(data, "message_id", None) or ""
        return {"code": 0, "msg": "success", "data": {"message_id": str(message_id)}}

    def run_long_connection(self, gateway) -> None:
        """阻塞运行飞书长连接；由 `FeishuGateway.run_long_connection()` 委托。"""
        from .longconn import LarkLongConnection  # 避免模块导入时就加载 SDK

        connection = LarkLongConnection(
            app_id=self.app_id,
            app_secret=self.app_secret,
            gateway=gateway,
            lark_module=self._lark,
            domain=self.domain,
            encrypt_key=config.FEISHU_ENCRYPT_KEY,
            verification_token=config.FEISHU_VERIFICATION_TOKEN,
            operator_allowlist=config.feishu_operator_allowlist(),
            log_level=self._log_level(),
            inbound_path=config.FEISHU_INBOUND,
        )
        connection.run()
