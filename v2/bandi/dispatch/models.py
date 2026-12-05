"""派单模型与纯映射；所有字段校验在进入队列前完成。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from .. import config
from ..conformance import idempotency_key
from ..errors import LocalInputError
from ..ids import dispatch_id as new_dispatch_id

CST = timezone(timedelta(hours=8))
DISPATCH_ID_RE = re.compile(r"^dsp-\d{8}-[0-9A-Z]{6}$")
VALID_SOURCES = {"feishu", "desktop", "verify"}


@dataclass(frozen=True)
class Dispatch:
    dispatch_id: str
    source: str
    assignee: str
    priority: int
    task: dict[str, Any]
    requester: str
    created_at: str

    def validate(self) -> None:
        if not DISPATCH_ID_RE.match(self.dispatch_id):
            raise LocalInputError(f"invalid dispatch_id: {self.dispatch_id}")
        if self.source not in VALID_SOURCES:
            raise LocalInputError(f"invalid source: {self.source}")
        if not self.assignee.strip():
            raise LocalInputError("assignee is required")
        if not 0 <= int(self.priority) <= 9:
            raise LocalInputError("priority must be 0..9")
        if not isinstance(self.task, dict):
            raise LocalInputError("task must be an object")
        text = self.task.get("text")
        if not isinstance(text, str) or not text.strip():
            raise LocalInputError("task.text is required")
        boundary = self.task.get("boundary") or {}
        if not isinstance(boundary, dict):
            raise LocalInputError("task.boundary must be an object")
        for key in ("allow", "deny"):
            value = boundary.get(key, [])
            if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
                raise LocalInputError(f"task.boundary.{key} must be a string list")

    def to_dict(self) -> dict[str, Any]:
        return {
            "dispatch_id": self.dispatch_id,
            "source": self.source,
            "assignee": self.assignee,
            "priority": int(self.priority),
            "task": self.task,
            "requester": self.requester,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "Dispatch":
        try:
            dispatch = cls(
                dispatch_id=str(payload["dispatch_id"]),
                source=str(payload["source"]),
                assignee=str(payload["assignee"]),
                priority=int(payload.get("priority", 5)),
                task=dict(payload["task"]),
                requester=str(payload.get("requester", "")),
                created_at=str(payload.get("created_at", "")),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise LocalInputError(f"invalid dispatch payload: {exc}") from exc
        dispatch.validate()
        return dispatch

    @property
    def idempotency_key(self) -> str:
        return idempotency_key(self.to_dict())

    def task_text(self) -> str:
        return str(self.task.get("text", ""))

    def task_title(self) -> str:
        return str(self.task.get("title") or self.task_text()[:40])


def route_assignee(text: str) -> str:
    if any(word in text for word in ("文档", "说明", "README")):
        return "writer-01"
    if any(word in text for word in ("审查", "评审", "review")):
        return "reviewer-01"
    return "coder-01"


def from_text(text: str, *, source: str = "feishu", requester: str = "ou_owner_01",
              assignee: str | None = None, priority: int = 5,
              now: datetime | None = None, seed: bytes | None = None) -> Dispatch:
    now = now or datetime.now(CST)
    text = text.strip()
    if not text:
        raise LocalInputError("task text is empty")
    dispatch = Dispatch(
        dispatch_id=new_dispatch_id(int(now.timestamp() * 1000), seed),
        source=source,
        assignee=assignee or route_assignee(text),
        priority=priority,
        task={
            "title": text[:40],
            "text": text,
            "boundary": {
                "allow": ["v2/", "docs/", "README.md", "m1/"],
                "deny": ["vendor/"],
            },
            "budget_micro_usd": config.DEFAULT_BUDGET_MICRO_USD,
        },
        requester=requester,
        created_at=now.isoformat(timespec="seconds"),
    )
    dispatch.validate()
    return dispatch
