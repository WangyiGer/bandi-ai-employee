"""文件派单队列：一单一个文件，目录即状态；原子替换，进程重启不丢单。"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from ..errors import LocalInputError
from .models import Dispatch

STATUS_DIRS = {
    "queued": "queue",
    "running": "running",
    "awaiting_approval": "awaiting_approval",
    "done": "done",
    "dead": "dead",
}


class FileDispatchQueue:
    def __init__(self, root: str | Path, lock: threading.RLock | None = None):
        self.root = Path(root)
        self._lock = lock or threading.RLock()
        for directory in STATUS_DIRS.values():
            (self.root / directory).mkdir(parents=True, exist_ok=True)

    def _dir(self, status: str) -> Path:
        if status not in STATUS_DIRS:
            raise LocalInputError(f"unknown queue status: {status}")
        return self.root / STATUS_DIRS[status]

    def _path(self, status: str, dispatch_id: str) -> Path:
        if "/" in dispatch_id or "\\" in dispatch_id or ".." in dispatch_id:
            raise LocalInputError("invalid dispatch_id")
        return self._dir(status) / f"{dispatch_id}.json"

    def _payload(self, dispatch: Dispatch, *, status: str, retry_count: int = 0,
                 slot: int | None = None, run_id: str | None = None,
                 last_error: str | None = None) -> dict[str, Any]:
        return {
            "dispatch": dispatch.to_dict(),
            "_queue": {
                "status": status,
                "retry_count": retry_count,
                "slot": slot,
                "run_id": run_id,
                "last_error": last_error,
                "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            },
        }

    def _write(self, path: Path, payload: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)

    def submit(self, dispatch: Dispatch, status: str = "queued") -> dict[str, Any]:
        dispatch.validate()
        with self._lock:
            existing = self.find(dispatch.dispatch_id)
            if existing is not None:
                return existing
            payload = self._payload(dispatch, status=status)
            self._write(self._path(status, dispatch.dispatch_id), payload)
            return payload

    def find(self, dispatch_id: str) -> dict[str, Any] | None:
        with self._lock:
            for status in STATUS_DIRS:
                path = self._path(status, dispatch_id)
                if path.exists():
                    return json.loads(path.read_text(encoding="utf-8"))
            return None

    def _scan(self, status: str) -> list[tuple[Path, dict[str, Any]]]:
        result = []
        for path in self._dir(status).glob("*.json"):
            try:
                result.append((path, json.loads(path.read_text(encoding="utf-8"))))
            except (OSError, json.JSONDecodeError):
                continue
        return result

    def list_by_status(self, status: str) -> list[Dispatch]:
        with self._lock:
            rows = [(path, payload["dispatch"]) for path, payload in self._scan(status)]
        rows.sort(key=lambda item: (int(item[1].get("priority", 5)),
                                    str(item[1].get("created_at", "")),
                                    str(item[1].get("dispatch_id"))))
        return [Dispatch.from_dict(payload) for _, payload in rows]

    def list_pending(self) -> list[Dispatch]:
        return self.list_by_status("queued")

    def list_payloads(self, status: str) -> list[dict[str, Any]]:
        """返回带 `_queue` 元数据的原始负载；恢复流程需要 run_id/approval_id。"""
        with self._lock:
            return [payload for _, payload in self._scan(status)]

    def position(self, dispatch_id: str) -> int:
        with self._lock:
            pending = self.list_pending()
        for index, dispatch in enumerate(pending, start=1):
            if dispatch.dispatch_id == dispatch_id:
                return index
        return 0

    def claim_next(self, slot: int) -> Dispatch | None:
        with self._lock:
            pending = self.list_pending()
            if not pending:
                return None
            dispatch = pending[0]
            payload = self.find(dispatch.dispatch_id)
            assert payload is not None
            self._path("queued", dispatch.dispatch_id).unlink(missing_ok=True)
            payload["_queue"].update({"status": "running", "slot": slot})
            self._write(self._path("running", dispatch.dispatch_id), payload)
            return dispatch

    def _move(self, dispatch_id: str, from_status: str, to_status: str, **meta) -> dict[str, Any]:
        with self._lock:
            source = self._path(from_status, dispatch_id)
            if not source.exists():
                raise LocalInputError(f"dispatch {dispatch_id} is not in {from_status}")
            payload = json.loads(source.read_text(encoding="utf-8"))
            payload["_queue"].update({"status": to_status, **meta})
            source.unlink()
            self._write(self._path(to_status, dispatch_id), payload)
            return payload

    def mark_done(self, dispatch_id: str, run_id: str) -> dict[str, Any]:
        return self._move(dispatch_id, "running", "done", run_id=run_id, slot=None)

    def mark_waiting(self, dispatch_id: str, run_id: str, approval_id: str) -> dict[str, Any]:
        return self._move(dispatch_id, "running", "awaiting_approval",
                          run_id=run_id, approval_id=approval_id, slot=None)

    def mark_running(self, dispatch_id: str, slot: int) -> dict[str, Any]:
        return self._move(dispatch_id, "awaiting_approval", "running", slot=slot, approval_id=None)

    def mark_dead(self, dispatch_id: str, error: str) -> dict[str, Any]:
        with self._lock:
            payload = self.find(dispatch_id)
            if payload is None:
                raise LocalInputError(f"dispatch not found: {dispatch_id}")
            retry = int(payload["_queue"].get("retry_count", 0)) + 1
            source_status = payload["_queue"]["status"]
            source = self._path(source_status, dispatch_id)
            payload["_queue"].update({"status": "dead", "retry_count": retry,
                                      "last_error": error[:500], "slot": None})
            if source.exists():
                source.unlink()
            self._write(self._path("dead", dispatch_id), payload)
            return payload

    def release(self, dispatch_id: str) -> dict[str, Any]:
        return self._move(dispatch_id, "awaiting_approval", "queued", approval_id=None)

    def replay(self, dispatch_id: str) -> dict[str, Any]:
        return self._move(dispatch_id, "dead", "queued", last_error=None)

    def count_running(self) -> int:
        with self._lock:
            return len(self._scan("running"))

    def update_run_id(self, dispatch_id: str, run_id: str) -> dict[str, Any]:
        with self._lock:
            payload = self.find(dispatch_id)
            if payload is None:
                raise LocalInputError(f"dispatch not found: {dispatch_id}")
            status = payload["_queue"]["status"]
            payload["_queue"]["run_id"] = run_id
            self._write(self._path(status, dispatch_id), payload)
            return payload
