"""治理闸：三态开关 / 墙钟 / 死人开关 / 拦截词，任何异常一律 fail-closed。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from ..dispatch.models import Dispatch
from .store import GovernanceStore

CST = timezone(timedelta(hours=8))
WINDOW_RE = re.compile(r"^(\d{2}):(\d{2})-(\d{2}):(\d{2})$")


@dataclass(frozen=True)
class GateDecision:
    allowed: bool
    need_card: bool = False
    reason: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"allowed": self.allowed, "need_card": self.need_card, "reason": self.reason}


class GovernanceGate:
    def __init__(self, store: GovernanceStore):
        self.store = store

    def can_start_run(self, dispatch: Dispatch, now: datetime | None = None) -> GateDecision:
        now = now or datetime.now(CST)
        if now.tzinfo is None:
            now = now.replace(tzinfo=CST)
        try:
            switch = self.store.get_switch()
        except Exception as exc:  # noqa: BLE001 - fail-closed 要求吞掉所有读取异常
            return GateDecision(False, False, {"kind": "governance_unavailable", "error": str(exc)})

        mode = switch.get("mode", "off")
        if mode == "off":
            return GateDecision(False, False, {"kind": "switch_off"})
        if mode not in ("on", "ask"):
            return GateDecision(False, False, {"kind": "invalid_mode", "mode": mode})

        window = switch.get("wall_clock_window") or "00:00-23:59"
        if not self._in_window(window, now):
            return GateDecision(False, False, {"kind": "outside_window", "window": window})

        ttl = int(switch.get("deadman_ttl_sec") or 0)
        if ttl > 0:
            heartbeat = switch.get("last_heartbeat")
            if not heartbeat:
                return GateDecision(False, False, {"kind": "deadman_expired", "ttl_sec": ttl})
            try:
                last = datetime.fromisoformat(heartbeat)
                if last.tzinfo is None:
                    last = last.replace(tzinfo=CST)
            except ValueError:
                return GateDecision(False, False, {"kind": "deadman_invalid", "last_heartbeat": heartbeat})
            if now - last > timedelta(seconds=ttl):
                return GateDecision(False, False, {"kind": "deadman_expired", "ttl_sec": ttl})

        soft_need_card = mode == "ask"
        soft_reason: dict[str, Any] = {"kind": "mode_ask"} if mode == "ask" else {}
        text = dispatch.task_text()
        for item in self.store.list_intercept_words():
            word = str(item.get("word") or "")
            if word and word in text:
                action = str(item.get("action") or "ask")
                reason = {
                    "kind": "intercept_word",
                    "word": word,
                    "scope": str(item.get("scope") or "global"),
                    "action": action,
                }
                if action == "deny":
                    return GateDecision(False, False, reason)
                soft_need_card = True
                soft_reason = reason

        if soft_need_card:
            if self.store.consume_grant(dispatch.dispatch_id):
                return GateDecision(True, False, {"kind": "granted"})
            return GateDecision(False, True, soft_reason)
        return GateDecision(True, False, {"kind": "ok"})

    @staticmethod
    def _in_window(window: str, now: datetime) -> bool:
        match = WINDOW_RE.match(window.strip())
        if not match:
            return False
        start_h, start_m, end_h, end_m = map(int, match.groups())
        if start_h > 23 or end_h > 23 or start_m > 59 or end_m > 59:
            return False
        minutes = now.hour * 60 + now.minute
        start = start_h * 60 + start_m
        end = end_h * 60 + end_m
        if start == end:
            return True
        if start < end:
            return start <= minutes < end
        return minutes >= start or minutes < end
