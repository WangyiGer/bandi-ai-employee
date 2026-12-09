"""飞书事件去重：进程内 dict + 只追加 JSONL，O(1) 判重，重启从当前账本恢复。"""

from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

from ..ledger import JsonlLedger

CST = timezone(timedelta(hours=8))


class EventDedup:
    def __init__(self, ledger: JsonlLedger):
        self.ledger = ledger
        self._lock = threading.RLock()
        self._seen: set[str] = set()
        self._claimed: set[str] = set()
        for record in ledger.load():
            key = record.get("dedup_key")
            if key:
                self._seen.add(str(key))

    def seen(self, key: str) -> bool:
        with self._lock:
            return key in self._seen or key in self._claimed

    def claim(self, key: str) -> bool:
        """Reserve an event before side effects; concurrent duplicates lose."""
        with self._lock:
            if key in self._seen or key in self._claimed:
                return False
            self._claimed.add(key)
            return True

    def commit(self, key: str, *, event_type: str,
               dispatch_id: str | None = None) -> None:
        with self._lock:
            self._claimed.discard(key)
            if key in self._seen:
                return
            self._seen.add(key)
            self.ledger.append({
                "dedup_key": key,
                "event_type": event_type,
                "dispatch_id": dispatch_id,
                "received_at": datetime.now(CST).isoformat(timespec="seconds"),
            })

    def release(self, key: str) -> None:
        """Give a failed uncommitted claim back so Feishu can retry it."""
        with self._lock:
            self._claimed.discard(key)

    def mark(self, key: str, *, event_type: str, dispatch_id: str | None = None) -> None:
        self.commit(key, event_type=event_type, dispatch_id=dispatch_id)

    def __len__(self) -> int:
        with self._lock:
            return len(self._seen)
