"""只追加 JSONL 账本：写入加锁、按大小原子轮转、重启只加载当前文件。"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Iterable

logger = logging.getLogger(__name__)


class JsonlLedger:
    def __init__(self, path: str | Path, max_bytes: int = 2 * 1024 * 1024,
                 keep_days: int = 7, lock: threading.RLock | None = None):
        self.path = Path(path)
        self.max_bytes = max(1024, int(max_bytes))
        self.keep_days = keep_days
        self._lock = lock or threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, record: dict) -> None:
        line = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        data = line.encode("utf-8")
        with self._lock:
            self._rotate_if_needed_locked(len(data))
            with self.path.open("ab") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())

    def load(self) -> list[dict]:
        with self._lock:
            if not self.path.exists():
                return []
            records: list[dict] = []
            with self.path.open("rb") as handle:
                for raw in handle:
                    if not raw.strip():
                        continue
                    try:
                        value = json.loads(raw.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        logger.warning("skip malformed ledger line in %s", self.path.name)
                        continue
                    if isinstance(value, dict):
                        records.append(value)
            return records

    def extend(self, records: Iterable[dict]) -> None:
        for record in records:
            self.append(record)

    def _rotate_if_needed_locked(self, incoming: int) -> None:
        try:
            if not self.path.exists():
                return
            if self.path.stat().st_size + incoming <= self.max_bytes:
                return
            stamp = time.strftime("%Y%m%d%H%M%S", time.localtime())
            backup = self.path.with_name(f"{self.path.name}.{stamp}.bak")
            os.replace(self.path, backup)
            self._prune_locked()
        except OSError as exc:
            # 轮转失败原文件原封不动，服务继续写；不因为运维动作停摆。
            logger.warning("ledger rotate skipped: %s", exc)

    def _prune_locked(self) -> None:
        cutoff = time.time() - self.keep_days * 86400
        for candidate in self.path.parent.glob(f"{self.path.name}.*.bak"):
            try:
                if candidate.stat().st_mtime < cutoff:
                    candidate.unlink()
            except OSError:
                logger.warning("ledger backup prune skipped: %s", candidate.name)
