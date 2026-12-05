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
        for record in ledger.load():
            key = record.get("dedup_key")
            if key:
                self._seen.add(str(key))

    def seen(self, key: str) -> bool:
        with self._lock:
            return key in self._seen

    def mark(self, key: str, *, event_type: str, dispatch_id: str | None = None) -> None:
        with self._lock:
            if key in self._seen:
                return
            self._seen.add(key)
            self.ledger.append({
                "dedup_key": key,
                "event_type": event_type,
                "dispatch_id": dispatch_id,
                "received_at": datetime.now(CST).isoformat(timespec="seconds"),
            })

    def __len__(self) -> int:
        with self._lock:
            return len(self._seen)
