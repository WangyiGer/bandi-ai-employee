"""卡片发送与死信：失败重试 3 次，仍失败落 deadletter，绝不回滚已完成的 run。"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .transport import CardTransport, TransportError

CST = timezone(timedelta(hours=8))


class DeadletterStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.connection = sqlite3.connect(self.path, check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        with self._lock, self.connection:
            self.connection.execute("""
                CREATE TABLE IF NOT EXISTS deadletter (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  card_type TEXT NOT NULL,
                  receive_id TEXT NOT NULL,
                  card_json TEXT NOT NULL,
                  attempts INTEGER NOT NULL DEFAULT 0,
                  last_error TEXT,
                  run_id TEXT,
                  created_at TEXT NOT NULL
                )
            """)

    def add(self, card_type: str, receive_id: str, card: dict[str, Any],
            attempts: int, error: str, run_id: str | None) -> int:
        with self._lock, self.connection:
            cursor = self.connection.execute(
                "INSERT INTO deadletter (card_type, receive_id, card_json, attempts, last_error, run_id, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (card_type, receive_id, json.dumps(card, ensure_ascii=False, sort_keys=True),
                 attempts, error[:500], run_id, datetime.now(CST).isoformat(timespec="seconds")),
            )
            return int(cursor.lastrowid)

    def list(self) -> list[dict]:
        with self._lock:
            rows = self.connection.execute("SELECT * FROM deadletter ORDER BY id").fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["card"] = json.loads(item.pop("card_json"))
            result.append(item)
        return result

    def get(self, deadletter_id: int) -> dict | None:
        with self._lock:
            row = self.connection.execute("SELECT * FROM deadletter WHERE id = ?", (deadletter_id,)).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["card"] = json.loads(item.pop("card_json"))
        return item

    def update(self, deadletter_id: int, attempts: int, error: str) -> None:
        with self._lock, self.connection:
            self.connection.execute(
                "UPDATE deadletter SET attempts = ?, last_error = ? WHERE id = ?",
                (attempts, error[:500], deadletter_id),
            )

    def delete(self, deadletter_id: int) -> None:
        with self._lock, self.connection:
            self.connection.execute("DELETE FROM deadletter WHERE id = ?", (deadletter_id,))

    def close(self) -> None:
        with self._lock:
            self.connection.close()


class CardOutbox:
    def __init__(self, transport: CardTransport, store: DeadletterStore, max_attempts: int = 3):
        self.transport = transport
        self.store = store
        self.max_attempts = max_attempts

    def send(self, receive_id: str, card: dict[str, Any], *, card_type: str,
             run_id: str | None = None) -> str | None:
        last_error = ""
        for _ in range(self.max_attempts):
            try:
                response = self.transport.send_card(receive_id, card)
                return str((response.get("data") or {}).get("message_id") or "")
            except TransportError as exc:
                last_error = str(exc)
        self.store.add(card_type, receive_id, card, self.max_attempts, last_error, run_id)
        return None

    def replay(self, deadletter_id: int) -> bool:
        item = self.store.get(deadletter_id)
        if item is None:
            return False
        # 人工重放视为一轮新的发送窗口：把计数归零，重新给满 3 次机会。
        self.store.update(deadletter_id, 0, "")
        last_error = ""
        for index in range(self.max_attempts):
            try:
                self.transport.send_card(item["receive_id"], item["card"])
                self.store.delete(deadletter_id)
                return True
            except TransportError as exc:
                last_error = str(exc)
                self.store.update(deadletter_id, index + 1, last_error)
        return False
