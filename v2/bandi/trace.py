"""最小 GenAI trace：按 OTel GenAI 语义写本地 JSONL，不引入 collector。

字段：trace_id/span_id/parent_span_id/run_id/name、gen_ai.operation.name、
gen_ai.request.model、gen_ai.tool.name、token/耗时/status。内容默认不落库。
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


def _trace_dir(directory: str | Path | None = None) -> Path:
    if directory is not None:
        return Path(directory)
    configured = os.environ.get("BANDI_TRACE_DIR")
    if configured:
        return Path(configured)
    return Path("var") / "traces"


class TraceRecorder:
    def __init__(self, run_id: str, *, model: str = "",
                 directory: str | Path | None = None, trace_id: str | None = None):
        self.run_id = run_id
        self.model = model
        self.trace_id = trace_id or uuid.uuid4().hex
        self.directory = _trace_dir(directory)
        self._lock = threading.Lock()

    def _write(self, event: dict[str, Any]) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"{datetime.now(timezone.utc):%Y-%m-%d}.jsonl"
        line = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
        with self._lock:
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")

    @contextmanager
    def span(self, name: str, operation: str, *, parent_span_id: str | None = None,
             attributes: dict[str, Any] | None = None) -> Iterator[dict[str, Any]]:
        span_id = uuid.uuid4().hex[:16]
        started = time.perf_counter()
        start_time = datetime.now(timezone.utc).isoformat()
        record: dict[str, Any] = {
            "trace_id": self.trace_id,
            "span_id": span_id,
            "parent_span_id": parent_span_id,
            "run_id": self.run_id,
            "name": name,
            "gen_ai.operation.name": operation,
            "status": "OK",
            "start_time": start_time,
        }
        if self.model:
            record["gen_ai.request.model"] = self.model
        for key, value in (attributes or {}).items():
            record[key] = value
        try:
            yield record
        except BaseException:
            record["status"] = "ERROR"
            raise
        finally:
            record["duration_ms"] = round((time.perf_counter() - started) * 1000, 2)
            record["time"] = datetime.now(timezone.utc).isoformat()
            self._write(record)


def read_trace(run_id: str, directory: str | Path | None = None) -> list[dict[str, Any]]:
    root = _trace_dir(directory)
    events: list[dict[str, Any]] = []
    if not root.exists():
        return events
    for path in sorted(root.glob("*.jsonl")):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("run_id") == run_id:
                events.append(event)
    events.sort(key=lambda item: (item.get("start_time") or item.get("time") or ""))
    return events
