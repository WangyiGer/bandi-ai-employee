"""本地 Web 控制台：替代飞书的单机入口。

- 只监听 127.0.0.1，不暴露公网；
- 任务提交/状态/结果/审批都在本机页面；
- SQLite 持久化任务历史；
- 默认只读，勾选“允许写文件/跑测试”才开放 fs.write/shell.test/http.get；
- 危险工具默认不开放；显式开启后仍需审批，审批通过后恢复 AgentLoop。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sqlite3
import subprocess
import threading
import time
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import config
from .errors import ConflictError, M1InteractionError, TaskStateError
from .local_agent import resume_task, run_task
from .m1client import make_client
from .trace import read_trace
from .progress import build_progress
from .selfdev.agent import run_selfdev
from .selfdev.review import review_repository
from .worker.providers.base import ProviderError
from .worker.providers.factory import build_provider, probe_provider
from .worker.providers.ollama import probe_model

WEB_ROOT = Path(__file__).with_name("web")
MAX_TASK_CHARS = 4000
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100
TASK_STATUSES = {
    "queued", "running", "waiting_approval", "succeeded", "failed", "cancelled",
    "outcome_unknown", "degraded", "error",
}
TERMINAL_STATUSES = {
    "succeeded", "failed", "cancelled", "outcome_unknown", "degraded", "error",
}
PATCH_PREVIEW_LIMIT = 20_000


def _patch_preview(task: dict) -> dict:
    """Return a bounded preview of a self-development patch, never arbitrary files."""
    result = task.get("result") or {}
    raw = result.get("patch_path")
    if not raw:
        return {"available": False, "reason": "no_patch"}
    try:
        path = Path(raw).resolve()
        allowed = (config.VAR / "selfdev" / "runs").resolve()
        path.relative_to(allowed)
        if not path.is_file():
            return {"available": False, "reason": "patch_missing"}
        size = path.stat().st_size
        with path.open("rb") as handle:
            raw = handle.read(PATCH_PREVIEW_LIMIT)
        text = raw.decode("utf-8", "replace")
    except (OSError, ValueError):
        return {"available": False, "reason": "patch_unavailable"}
    return {
        "available": True,
        "name": path.name,
        "size": size,
        "text": text,
        "truncated": size > PATCH_PREVIEW_LIMIT,
    }

RETRYABLE_STATUSES = {
    "succeeded", "failed", "cancelled", "degraded", "error",
}
logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class TaskStore:
    def __init__(self, path: str | Path):
        self.path = path
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute(
            """CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY,
                task TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'task',
                write INTEGER NOT NULL DEFAULT 0,
                dangerous INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT,
                run_id TEXT,
                result_json TEXT,
                error TEXT,
                context_json TEXT NOT NULL DEFAULT '{}'
            )"""
        )
        columns = {row[1] for row in self.conn.execute("PRAGMA table_info(tasks)")}
        if "mode" not in columns:
            self.conn.execute("ALTER TABLE tasks ADD COLUMN mode TEXT NOT NULL DEFAULT 'task'")
        if "context_json" not in columns:
            self.conn.execute("ALTER TABLE tasks ADD COLUMN context_json TEXT NOT NULL DEFAULT '{}'")
        self.conn.commit()

    def create(self, record: dict) -> None:
        with self._lock:
            self.conn.execute(
                """INSERT INTO tasks
                   (id, task, mode, write, dangerous, status, created_at, started_at, finished_at,
                    run_id, result_json, error, context_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (record["id"], record["task"], record.get("mode", "task"),
                 int(record["write"]), int(record["dangerous"]),
                 record["status"], record["created_at"], record.get("started_at"),
                 record.get("finished_at"), record.get("run_id"),
                 json.dumps(record.get("result"), ensure_ascii=False)
                 if record.get("result") is not None else None,
                 record.get("error"),
                 json.dumps(record.get("context") or {}, ensure_ascii=False)),
            )
            self.conn.commit()

    def update(self, task_id: str, **fields) -> None:
        allowed = {"status", "started_at", "finished_at", "run_id", "result_json", "error"}
        pairs = []
        values = []
        for key, value in fields.items():
            if key not in allowed:
                raise ValueError(f"unknown task field: {key}")
            pairs.append(f"{key} = ?")
            values.append(value)
        if not pairs:
            return
        values.append(task_id)
        with self._lock:
            self.conn.execute(f"UPDATE tasks SET {', '.join(pairs)} WHERE id = ?", values)
            self.conn.commit()

    def get(self, task_id: str) -> dict:
        with self._lock:
            row = self.conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise KeyError(task_id)
        record = dict(row)
        record["write"] = bool(record["write"])
        record["dangerous"] = bool(record["dangerous"])
        record["result"] = (json.loads(record.pop("result_json"))
                            if record.get("result_json") else None)
        record["context"] = json.loads(record.pop("context_json") or "{}")
        return record

    def list(self, *, statuses: tuple[str, ...] | None = None,
             limit: int | None = None, offset: int = 0) -> list[dict]:
        sql = """SELECT id, task, mode, write, dangerous, status, created_at, finished_at, run_id
                 FROM tasks"""
        params: list[object] = []
        if statuses:
            placeholders = ", ".join("?" for _ in statuses)
            sql += f" WHERE status IN ({placeholders})"
            params.extend(statuses)
        sql += " ORDER BY created_at DESC, id DESC"
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params.extend((limit, offset))
        with self._lock:
            rows = self.conn.execute(sql, params).fetchall()
        return [{
            "id": row["id"], "task": row["task"], "mode": row["mode"],
            "write": bool(row["write"]),
            "dangerous": bool(row["dangerous"]), "status": row["status"],
            "created_at": row["created_at"], "finished_at": row["finished_at"],
            "run_id": row["run_id"],
        } for row in rows]

    def count(self, *, status: str | None = None) -> int:
        with self._lock:
            if status:
                row = self.conn.execute("SELECT COUNT(*) FROM tasks WHERE status = ?",
                                        (status,)).fetchone()
            else:
                row = self.conn.execute("SELECT COUNT(*) FROM tasks").fetchone()
        return int(row[0])

    def mark_stale(self) -> None:
        """服务重启时只处理明确中断的 queued/running；等待审批的保留。"""
        with self._lock:
            self.conn.execute(
                """UPDATE tasks SET status = 'error', error = 'service_restarted',
                   finished_at = ? WHERE status IN ('queued', 'running')""",
                (_now(),),
            )
            self.conn.commit()

    def close(self) -> None:
        with self._lock:
            self.conn.close()


class LocalTaskService:
    def __init__(self, *, runner=run_task, resumer=resume_task,
                 reviewer=review_repository, developer=run_selfdev,
                 model: str = "qwen3:4b",
                 base_url: str = "http://127.0.0.1:11434/v1",
                 m1_mode: str = config.M1_MODE, max_turns: int = 12,
                 max_workers: int = 2, db_path: str | Path | None = None,
                 client=None, provider=None, provider_name: str = "ollama",
                 on_update=None, review_tests: bool = False):
        self.runner = runner
        self.resumer = resumer
        self.reviewer = reviewer
        self.developer = developer
        self.review_tests = review_tests
        self.model = model
        self.base_url = base_url
        self.m1_mode = m1_mode
        self.max_turns = max_turns
        self.provider = provider
        self.provider_name = provider_name
        self.on_update = on_update
        self._slots = threading.Semaphore(max_workers)
        self._lock = threading.RLock()
        self._idle = threading.Condition(self._lock)
        self._approval_inflight: set[str] = set()
        self._cancel_inflight: set[str] = set()
        self._cancel_confirmed: set[str] = set()
        self._cancel_events: dict[str, threading.Event] = {}
        self._workers: set[threading.Thread] = set()
        self._closed = False
        path = db_path if db_path is not None else config.VAR / "local_web" / "tasks.db"
        self.store = TaskStore(path)
        self.client = client or make_client(m1_mode)
        self.recovery = self._recover_interrupted()
        self._dependency_cache: tuple[float, dict] = (0.0, {})

    def _recover_interrupted(self) -> dict:
        """重启后只读 M1 状态；不自动重跑可能已经产生副作用的 run。"""
        if self.m1_mode != "http":
            self.store.mark_stale()
            return {"mode": "stub", "count": 0, "items": []}
        items: list[dict] = []
        for summary in self.store.list(statuses=("queued", "running")):
            task_id = summary["id"]
            record = self.store.get(task_id)
            run_id = record.get("run_id")
            if not run_id:
                self.store.update(task_id, status="error",
                                  error="interrupted before run_id; manual review",
                                  finished_at=_now())
                items.append({"task_id": task_id, "result": "error_no_run"})
                continue
            try:
                view = self.client.get_run(str(run_id))
            except Exception as exc:  # noqa: BLE001 - 保留任务供人工处理
                self.store.update(task_id, status="error",
                                  error=f"m1_unreachable: {type(exc).__name__}: {exc}",
                                  finished_at=_now())
                items.append({"task_id": task_id, "result": "error_m1_unreachable"})
                continue
            run_status = str(view.get("status") or "")
            if run_status in ("succeeded", "failed", "cancelled", "outcome_unknown", "degraded"):
                self.store.update(task_id, status=run_status, error=None, finished_at=_now())
                items.append({"task_id": task_id, "result": run_status})
            elif run_status == "waiting_approval":
                result = record.get("result") or {}
                if result.get("pending"):
                    self.store.update(task_id, status="waiting_approval",
                                      error=None, finished_at=None)
                    items.append({"task_id": task_id, "result": "waiting_approval"})
                else:
                    self.store.update(task_id, status="error",
                                      error="waiting_approval missing pending state; manual review",
                                      finished_at=_now())
                    items.append({"task_id": task_id, "result": "error_missing_pending"})
            elif run_status == "running":
                # 进程已死，不能让 M1 一直占着预算。没有回执的尝试会被 M1 落为
                # outcome_unknown；没有 issued 尝试则落 failed，均不自动重试。
                self._close_interrupted_run(task_id, str(run_id), status=run_status)
                items.append({"task_id": task_id, "result": self.store.get(task_id)["status"]})
            elif run_status == "created":
                # 尚未 start，没有副作用；先 start（reserve 0）再 finish，避免留下 created。
                self._close_interrupted_run(task_id, str(run_id), status=run_status)
                items.append({"task_id": task_id, "result": self.store.get(task_id)["status"]})
            else:
                self.store.update(task_id, status="error",
                                  error=f"interrupted_run_status={run_status}; manual review",
                                  finished_at=_now())
                items.append({"task_id": task_id, "result": "error_interrupted"})
        return {"mode": "http", "count": len(items), "items": items}

    def _close_interrupted_run(self, task_id: str, run_id: str, *, status: str) -> None:
        """把已死进程留下的 running/created run 收到 failed，释放预算。"""
        try:
            if status == "created":
                self.client.start_run(run_id, f"recover-start-{task_id}-{uuid.uuid4().hex[:8]}",
                                      reserve_micro_usd=0)
            closed = self.client.finish_run(
                run_id, f"recover-{task_id}-{uuid.uuid4().hex[:8]}", "failed", 0, [])
            final_status = str(closed.get("status") or "failed")
            self.store.update(task_id, status=final_status,
                              error=f"recovered_interrupted_run={final_status}",
                              finished_at=_now())
        except Exception as exc:  # noqa: BLE001
            self.store.update(task_id, status="error",
                              error=f"recover_finish_failed: {type(exc).__name__}: {exc}",
                              finished_at=_now())

    def _make_worker(self, target, task_id: str, name: str, *,
                     allow_closed: bool = False) -> threading.Thread:
        def run() -> None:
            try:
                target(task_id)
            finally:
                with self._idle:
                    self._workers.discard(threading.current_thread())
                    self._idle.notify_all()

        worker = threading.Thread(target=run, name=name, daemon=True)
        with self._idle:
            if self._closed and not allow_closed:
                raise ValueError("service is closed")
            self._workers.add(worker)
        return worker

    def _start_worker(self, worker: threading.Thread) -> None:
        try:
            worker.start()
        except Exception:
            with self._idle:
                self._workers.discard(worker)
                self._idle.notify_all()
            raise

    def _publish(self, task_id: str, record: dict | None = None) -> None:
        if self.on_update is None:
            return
        try:
            self.on_update(record if record is not None else self.get(task_id))
        except Exception:  # noqa: BLE001 - 通知失败不能改写已提交的任务状态
            logger.exception("task update listener failed: task_id=%s", task_id)

    def submit(self, task: str, *, mode: str = "task", write: bool = False,
               dangerous: bool = False, context: dict | None = None) -> dict:
        text = str(task or "").strip()
        if not text:
            raise ValueError("task is required")
        if self._halt_state_best_effort():
            raise TaskStateError("control plane is halted; resume before submitting tasks")
        if len(text) > MAX_TASK_CHARS:
            raise ValueError(f"task exceeds {MAX_TASK_CHARS} chars")
        mode = str(mode or "task")
        if mode not in ("task", "review", "develop"):
            raise ValueError("mode must be task, review or develop")
        if mode == "review":
            write, dangerous = False, False
        elif mode == "develop":
            write, dangerous = True, False
        task_id = f"task-{uuid.uuid4().hex[:12]}"
        record = {
            "id": task_id, "task": text, "mode": mode, "write": bool(write),
            "dangerous": bool(dangerous), "status": "queued",
            "created_at": _now(), "started_at": None, "finished_at": None,
            "run_id": None, "result": None, "error": None,
            "context": context or {},
        }
        with self._idle:
            if self._closed:
                raise ValueError("service is closed")
            self.store.create(record)
            worker = self._make_worker(self._work, task_id, f"local-task-{task_id}")
        self._publish(task_id)
        self._start_worker(worker)
        return self.get(task_id)

    def _work(self, task_id: str) -> None:
        with self._slots:
            with self._lock:
                record = self.store.get(task_id)
                if record["status"] != "queued":
                    return
                self.store.update(task_id, status="running", started_at=_now())
                cancel_event = self._cancel_events.setdefault(task_id, threading.Event())
            try:
                def persist_run(run_id: str) -> None:
                    with self._lock:
                        self.store.update(task_id, run_id=run_id)

                if record["mode"] == "review":
                    report = self.reviewer(root=config.ROOT, run_tests=self.review_tests,
                                           cancel_event=cancel_event)
                    result = {
                        "status": "succeeded" if report.ok else "failed",
                        "mode": "review",
                        "content": report.summary,
                        "review": report.to_dict(),
                    }
                elif record["mode"] == "develop":
                    result = self.developer(
                        requirement=record["task"], model=self.model,
                        base_url=self.base_url, m1_mode=self.m1_mode,
                        max_turns=max(16, self.max_turns), client=self.client,
                        on_run=persist_run, provider=self.provider,
                        cancel_event=cancel_event,
                    )
                else:
                    result = self.runner(
                        task=record["task"], model=self.model, base_url=self.base_url,
                        m1_mode=self.m1_mode, write=record["write"],
                        dangerous=record["dangerous"], max_turns=self.max_turns,
                        client=self.client, on_run=persist_run,
                        provider=self.provider, cancel_event=cancel_event,
                    )
                self._save_result(task_id, result)
            except Exception as exc:  # noqa: BLE001 - 单任务失败不能拖垮服务
                self._mark_error(task_id, exc)

    def _resume(self, task_id: str) -> None:
        with self._slots:
            record = self.get(task_id)
            result = record.get("result") or {}
            pending = result.get("pending") or {}
            with self._lock:
                cancel_event = self._cancel_events.setdefault(task_id, threading.Event())
            try:
                output = self.resumer(
                    task=record["task"], run_id=record.get("run_id") or result.get("run_id"),
                    pending=pending, model=self.model, base_url=self.base_url,
                    m1_mode=self.m1_mode, write=record["write"],
                    dangerous=record["dangerous"], max_turns=self.max_turns,
                    client=self.client, provider=self.provider,
                    cancel_event=cancel_event,
                )
                self._save_result(task_id, output)
            except Exception as exc:  # noqa: BLE001
                self._mark_error(task_id, exc)

    @staticmethod
    def _cancel_final(record: dict) -> bool:
        result = record.get("result") or {}
        return bool(record.get("status") == "cancelled" or
                    (record.get("status") == "outcome_unknown" and result.get("cancel")))

    def _mark_error(self, task_id: str, exc: Exception) -> None:
        with self._lock:
            if task_id in self._cancel_confirmed:
                return
            current = self.store.get(task_id)
            if self._cancel_final(current):
                return
            self.store.update(task_id, status="error",
                              error=f"{type(exc).__name__}: {exc}",
                              finished_at=_now())
            self._cancel_events.pop(task_id, None)
        self._publish(task_id)

    def _save_result(self, task_id: str, result: dict) -> None:
        status = str(result.get("status") or "failed")
        error = result.get("error") or None
        if status == "succeeded":
            error = None
        with self._lock:
            if task_id in self._cancel_confirmed:
                return
            current = self.store.get(task_id)
            if self._cancel_final(current):
                # 用户已在运行中取消，晚到的结果不能把任务改回成功/失败。
                return
            self.store.update(
                task_id, status=status,
                run_id=result.get("run_id"),
                result_json=json.dumps(result, ensure_ascii=False),
                error=error,
                finished_at=None if status in ("queued", "running", "waiting_approval") else _now(),
            )
            if status in TERMINAL_STATUSES:
                self._cancel_events.pop(task_id, None)
            # 通知必须携带刚更新的记录，避免重读拿到旧状态导致审批卡漏发。
            updated = self.store.get(task_id)
        self._publish(task_id, updated)

    def _reconcile_m1_terminal(self, task_id: str, run_id: str | None) -> dict:
        """Pull a terminal M1 state back into the local task when an operation lost a race."""
        if not run_id:
            return self.get(task_id)
        try:
            view = self.client.get_run(str(run_id))
        except Exception:  # noqa: BLE001 - reconciliation must not replace the original error
            return self.get(task_id)
        m1_status = str(view.get("status") or "")
        if m1_status not in TERMINAL_STATUSES:
            return self.get(task_id)
        with self._lock:
            current = self.store.get(task_id)
            if current["status"] in TERMINAL_STATUSES:
                return current
            result = current.get("result") or {}
            result["status"] = m1_status
            result["reconciled_from_m1"] = m1_status
            error = f"M1 已完成（{m1_status}），本地状态已对账"
            self.store.update(
                task_id, status=m1_status,
                result_json=json.dumps(result, ensure_ascii=False),
                error=error, finished_at=_now(),
            )
            self._cancel_events.pop(task_id, None)
        self._publish(task_id)
        return self.get(task_id)

    def approve(self, task_id: str, decision: str, *, operator: str = "local-ui",
                expected_run_id: str | None = None,
                expected_approval_id: str | None = None) -> dict:
        if decision not in ("approved", "rejected"):
            raise ValueError("decision must be approved or rejected")
        with self._lock:
            if self._closed:
                raise ValueError("service is closed")
            record = self.store.get(task_id)
            if record["status"] != "waiting_approval":
                raise ValueError("task is not waiting for approval")
            result = record.get("result") or {}
            pending = result.get("pending") or {}
            run_id = record.get("run_id") or result.get("run_id")
            approval_id = pending.get("approval_id")
            if not run_id or not approval_id:
                raise ValueError("task is missing run_id/approval_id")
            if ((expected_run_id is not None and str(run_id) != str(expected_run_id))
                    or (expected_approval_id is not None
                        and str(approval_id) != str(expected_approval_id))):
                raise ValueError("approval does not match current pending state")
            if task_id in self._approval_inflight:
                raise ValueError("approval is already being processed")
            if task_id in self._cancel_inflight:
                raise ValueError("task cancellation is being processed")
            # 只保护本地状态读取/去重；M1 网络调用放到锁外，避免慢请求阻塞所有任务。
            self._approval_inflight.add(task_id)
        m1_decision = "approved" if decision == "approved" else "denied"
        key = f"local-approval-{task_id}-{approval_id}-{m1_decision}"
        resume = False
        resume_worker = None
        try:
            try:
                self.client.resolve_approval(run_id, approval_id, m1_decision, operator, key)
            except ConflictError as exc:
                if exc.code == "approval_expired":
                    with self._lock:
                        result["status"] = "cancelled"
                        result["error"] = "审批超时，M1 已取消；危险工具未执行"
                        self.store.update(task_id, status="cancelled",
                                          result_json=json.dumps(result, ensure_ascii=False),
                                          error="审批超时，任务已取消", finished_at=_now())
                    self._publish(task_id)
                    return self.get(task_id)
                reconciled = self._reconcile_m1_terminal(task_id, run_id)
                if reconciled["status"] in TERMINAL_STATUSES:
                    return reconciled
                raise
            with self._lock:
                if decision == "rejected":
                    result["status"] = "cancelled"
                    result["error"] = "审批已拒绝，危险工具未执行"
                    self.store.update(task_id, status="cancelled",
                                      result_json=json.dumps(result, ensure_ascii=False),
                                      error=result["error"], finished_at=_now())
                else:
                    self.store.update(task_id, status="running")
                    resume = True
            if decision == "rejected":
                self._publish(task_id)
            return self.get(task_id)
        finally:
            with self._idle:
                if resume:
                    resume_worker = self._make_worker(
                        self._resume, task_id, f"local-resume-{task_id}", allow_closed=True)
                self._approval_inflight.discard(task_id)
                self._idle.notify_all()
            if resume_worker is not None:
                self._start_worker(resume_worker)

    def cancel(self, task_id: str, *, reason: str = "manual_cancel",
               operator: str = "local-ui") -> dict:
        """取消本地任务。

        - queued：本地直接取消，worker 拿到信号量后会发现状态已变而不再执行；
        - waiting_approval / running：先让 M1 cancel，成功后再落本地终态；
        - running 且 M1 有 issued 未回执 attempt：不伪装成 cancelled，落 outcome_unknown。
        """
        reason = str(reason or "manual_cancel").strip()[:200] or "manual_cancel"
        with self._lock:
            if self._closed:
                raise ValueError("service is closed")
            record = self.store.get(task_id)
            status = record["status"]
            if status in TERMINAL_STATUSES:
                raise TaskStateError("task is already finished")
            if status not in ("queued", "waiting_approval", "running"):
                raise TaskStateError(f"task status {status} cannot be cancelled")
            result = record.get("result") or {}
            run_id = record.get("run_id") or result.get("run_id")
            if status in ("waiting_approval", "running") and not run_id:
                # Local review tasks do not create an M1 run. They still need a
                # cancellation path; otherwise the UI offers a button that is
                # guaranteed to fail while pytest/Maven is still running.
                result["status"] = "cancelled"
                result["cancel"] = {"reason": reason, "operator": operator,
                                    "m1_status": "local"}
                self._cancel_confirmed.add(task_id)
                self._cancel_events.setdefault(task_id, threading.Event()).set()
                self.store.update(
                    task_id, status="cancelled",
                    result_json=json.dumps(result, ensure_ascii=False),
                    error=f"已取消：{reason}" if reason != "manual_cancel" else "已取消（本地任务）",
                    finished_at=_now(),
                )
                return self.get(task_id)
            if task_id in self._cancel_inflight:
                raise TaskStateError("task cancellation is already being processed")
            if task_id in self._approval_inflight:
                raise TaskStateError("approval is being processed")
            self._cancel_inflight.add(task_id)

        try:
            target_status = "cancelled"
            if status in ("waiting_approval", "running"):
                m1_result = self.client.cancel_run(
                    str(run_id), f"local-cancel-{task_id}-{run_id}", reason)
                target_status = str(m1_result.get("status") or "cancelled")
                if target_status not in ("cancelled", "outcome_unknown"):
                    target_status = "cancelled"
                with self._lock:
                    self._cancel_confirmed.add(task_id)
                    self._cancel_events.setdefault(task_id, threading.Event()).set()
            with self._lock:
                current = self.store.get(task_id)
                current_status = current["status"]
                if self._cancel_final(current):
                    return current
                if current_status in TERMINAL_STATUSES:
                    return current
                if current_status not in (status, "waiting_approval"):
                    raise TaskStateError("task state changed before cancellation")
                result = current.get("result") or {}
                result["status"] = target_status
                result["cancel"] = {"reason": reason, "operator": operator,
                                    "m1_status": target_status}
                if target_status == "outcome_unknown":
                    error = "运行中取消：存在未回执工具，结果未知，需人工复核"
                elif reason != "manual_cancel":
                    error = f"已取消：{reason}"
                elif current_status == "queued":
                    error = "已取消（未开始执行）"
                elif current_status == "waiting_approval":
                    error = "已取消（审批未处理，危险工具未执行）"
                else:
                    error = "已取消（运行中）"
                self.store.update(
                    task_id, status=target_status,
                    result_json=json.dumps(result, ensure_ascii=False),
                    error=error, finished_at=_now(),
                )
                self._cancel_events.pop(task_id, None)
        except ConflictError as exc:
            if exc.code == "already_terminal":
                # M1 已经先完成；以 worker 落盘/轮询到的真实状态为准。
                return self._reconcile_m1_terminal(task_id, run_id)
            raise
        finally:
            with self._idle:
                self._cancel_inflight.discard(task_id)
                self._cancel_confirmed.discard(task_id)
                self._cancel_events.pop(task_id, None)
                self._idle.notify_all()

        self._publish(task_id)
        return self.get(task_id)

    def retry(self, task_id: str) -> dict:
        """用原任务参数创建一个新任务；不在原记录上复活，保留历史。"""
        with self._lock:
            record = self.store.get(task_id)
            if record["status"] not in RETRYABLE_STATUSES:
                raise TaskStateError(
                    "only finished tasks can be retried; outcome_unknown requires manual review")
            context = dict(record.get("context") or {})
            task = record["task"]
            mode = record["mode"]
            write = record["write"]
            dangerous = record["dangerous"]
        context["retry_of"] = task_id
        return self.submit(
            task, mode=mode, write=write, dangerous=dangerous, context=context)

    def list(self) -> list[dict]:
        with self._lock:
            return self.store.list()

    def query_tasks(self, *, page: int = 1, page_size: int = DEFAULT_PAGE_SIZE,
                    status: str | None = None) -> dict:
        if page < 1:
            raise ValueError("page must be >= 1")
        if page_size < 1 or page_size > MAX_PAGE_SIZE:
            raise ValueError(f"page_size must be between 1 and {MAX_PAGE_SIZE}")
        status = str(status or "").strip() or None
        if status is not None and status not in TASK_STATUSES:
            raise ValueError(f"unknown task status: {status}")
        with self._lock:
            total = self.store.count(status=status)
            tasks = self.store.list(
                statuses=(status,) if status else None,
                limit=page_size, offset=(page - 1) * page_size,
            )
        return {
            "tasks": tasks, "total": total, "page": page, "page_size": page_size,
            "pages": (total + page_size - 1) // page_size,
        }

    def get(self, task_id: str) -> dict:
        with self._lock:
            return self.store.get(task_id)

    def _dependencies(self) -> dict:
        """短缓存探测模型与 M1；健康页不应在依赖掉线时仍显示 ok。"""
        now = time.monotonic()
        timestamp, cached = self._dependency_cache
        ttl = 30 if self.provider is not None else 3
        if cached and now - timestamp < ttl:
            return cached
        if self.provider is not None:
            model_ready, model_error = probe_provider(self.provider, timeout=3)
        else:
            model_ready, model_error = probe_model(self.base_url, timeout=2)
        m1_ready = None
        m1_error = ""
        if self.m1_mode == "http":
            try:
                probe = getattr(self.client, "health", None)
                if callable(probe):
                    m1_ready = str(probe().get("status") or "") == "ok"
                else:
                    m1_ready = None
            except Exception as exc:  # noqa: BLE001
                m1_ready = False
                m1_error = f"{type(exc).__name__}: {exc}"
        result = {"model_ready": model_ready, "m1_ready": m1_ready,
                  "dependency_error": "; ".join(part for part in (model_error, m1_error) if part)}
        self._dependency_cache = (now, result)
        return result

    def _feishu_status(self) -> dict:
        """读飞书服务心跳；超过 30 秒未刷新即视为离线。"""
        try:
            age = max(0.0, time.time() - config.FEISHU_HEARTBEAT.stat().st_mtime)
        except OSError:
            return {"feishu_ready": False, "feishu_age_seconds": None}
        return {"feishu_ready": age <= 30.0, "feishu_age_seconds": round(age, 1)}

    def ready(self) -> dict:
        """就绪探针：依赖可用且未被人工停机时返回 ready，否则返回 not_ready。"""
        health = self.health()
        checks = {
            "model": bool(health["model_ready"]),
            "m1": health["m1_ready"] is not False,
            "halted": not bool(health["halted"]),
        }
        ready = all(checks.values())
        reasons = [name for name, ok in checks.items() if not ok]
        return {
            "ready": ready,
            "status": "ready" if ready else "not_ready",
            "reasons": reasons,
            "checks": checks,
            "model_ready": health["model_ready"],
            "m1_ready": health["m1_ready"],
            "feishu_ready": health.get("feishu_ready"),
            "halted": health["halted"],
        }

    def health(self) -> dict:
        dependencies = self._dependencies()
        degraded = not dependencies["model_ready"] or dependencies["m1_ready"] is False
        return {"status": "degraded" if degraded else "ok", "mode": "local",
                "model": self.model, "provider": self.provider_name,
                "m1_mode": self.m1_mode, "halted": self._halt_state_best_effort(),
                "service": "bandi-local-web", "recovered": self.recovery.get("count", 0),
                **dependencies, **self._feishu_status()}

    def _halt_state_best_effort(self) -> bool:
        try:
            return bool(self.client.halt_state().get("halted"))
        except Exception:  # noqa: BLE001 - 健康检查不因停止权探测失败而整体失败
            return False

    def halt_state(self) -> dict:
        return self.client.halt_state()

    def halt(self, operator: str, reason: str = "") -> dict:
        return self.client.halt(operator, reason)

    def resume(self, operator: str) -> dict:
        return self.client.resume(operator)

    def close(self, timeout: float | None = 30.0) -> None:
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._idle:
            if threading.current_thread() in self._workers:
                raise RuntimeError("cannot close service from a task worker")
            self._closed = True
            while self._workers or self._approval_inflight or self._cancel_inflight:
                if deadline is None:
                    self._idle.wait()
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    logger.warning("service close timed out; workers still active")
                    return
                self._idle.wait(min(0.1, remaining))
            self._cancel_events.clear()
            self.store.close()


class Handler(BaseHTTPRequestHandler):
    service: LocalTaskService

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _html(self, status: int, filename: str = "simple.html") -> None:
        body = (WEB_ROOT / filename).read_bytes()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _origin_allowed(self) -> bool:
        """Reject browser cross-site writes while keeping CLI/local clients usable."""
        origin = self.headers.get("Origin")
        if not origin:
            return True
        try:
            parsed = urlsplit(origin)
            port = parsed.port
        except ValueError:
            return False
        if parsed.scheme not in ("http", "https"):
            return False
        if parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
            return False
        return port == self.server.server_address[1]

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            return self._html(200, "simple.html")
        if path in ("/advanced", "/advanced.html"):
            return self._html(200, "index.html")
        if path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return None
        if path == "/api/session/ping":
            monitor = getattr(self, "session_monitor", None)
            if monitor is not None:
                monitor.ping()
            return self._json(200, {"ok": True})
        if path == "/api/health":
            return self._json(200, self.service.health())
        if path == "/api/ready":
            result = self.service.ready()
            return self._json(200 if result["ready"] else 503, result)
        if path == "/api/halt":
            return self._json(200, self.service.halt_state())
        if path == "/api/progress":
            return self._json(200, build_progress())
        if path == "/api/tasks":
            query = parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
            try:
                page = int(query.get("page", ["1"])[0])
                page_size = int(query.get("page_size", [str(DEFAULT_PAGE_SIZE)])[0])
                status = query.get("status", [""])[0]
                return self._json(200, self.service.query_tasks(
                    page=page, page_size=page_size, status=status))
            except ValueError as exc:
                return self._json(400, {"error": str(exc)})
        if path.startswith("/api/tasks/") and path.endswith("/patch"):
            task_id = path.split("/")[3]
            try:
                task = self.service.get(task_id)
            except KeyError:
                return self._json(404, {"error": "task_not_found"})
            return self._json(200, _patch_preview(task))
        if path.startswith("/api/tasks/") and path.endswith("/trace"):
            task_id = path.split("/")[3]
            try:
                task = self.service.get(task_id)
            except KeyError:
                return self._json(404, {"error": "task_not_found"})
            run_id = task.get("run_id")
            if not run_id:
                return self._json(404, {"error": "run_not_started"})
            events = read_trace(run_id)
            return self._json(200, {"run_id": run_id, "count": len(events), "events": events})
        if path.startswith("/api/tasks/"):
            task_id = path.rsplit("/", 1)[-1]
            try:
                return self._json(200, self.service.get(task_id))
            except KeyError:
                return self._json(404, {"error": "task_not_found"})
        return self._json(404, {"error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802
        if not self._origin_allowed():
            return self._json(403, {"error": "forbidden_origin"})
        path = self.path.split("?", 1)[0]
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 0 or length > 256 * 1024:
                raise ValueError("invalid body size")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            body = json.loads(raw.decode("utf-8"))
            if not isinstance(body, dict):
                raise ValueError("body must be an object")
            if path == "/api/session/leave":
                monitor = getattr(self, "session_monitor", None)
                if monitor is not None:
                    monitor.leave()
                return self._json(200, {"ok": True})
            if path == "/api/halt":
                return self._json(200, self.service.halt(
                    str(body.get("operator") or "local-web"),
                    str(body.get("reason") or "")))
            if path == "/api/resume":
                return self._json(200, self.service.resume(
                    str(body.get("operator") or "local-web")))
            if path == "/api/tasks":
                record = self.service.submit(
                    str(body.get("task") or ""),
                    mode=str(body.get("mode") or "task"),
                    write=bool(body.get("write", False)),
                    dangerous=bool(body.get("dangerous", False)),
                )
                return self._json(202, record)
            if path.startswith("/api/tasks/") and path.endswith("/cancel"):
                task_id = path.split("/")[3]
                return self._json(200, self.service.cancel(
                    task_id, reason=str(body.get("reason") or "manual_cancel")))
            if path.startswith("/api/tasks/") and path.endswith("/retry"):
                task_id = path.split("/")[3]
                return self._json(202, self.service.retry(task_id))
            if path.startswith("/api/tasks/") and path.endswith("/approve"):
                task_id = path.split("/")[3]
                return self._json(200, self.service.approve(
                    task_id, str(body.get("decision") or ""),
                    expected_run_id=(str(body["run_id"]) if body.get("run_id") else None),
                    expected_approval_id=(str(body["approval_id"])
                                          if body.get("approval_id") else None),
                ))
            return self._json(404, {"error": "not_found"})
        except KeyError:
            return self._json(404, {"error": "task_not_found"})
        except TaskStateError as exc:
            return self._json(409, {"error": str(exc)})
        except ConflictError as exc:
            return self._json(409, {"error": str(exc), "code": exc.code})
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return self._json(400, {"error": str(exc)})
        except M1InteractionError as exc:
            return self._json(502, {"error": "m1_error", "detail": str(exc)})
        except Exception as exc:  # noqa: BLE001 - 保证 HTTP 连接不会半途断开
            return self._json(500, {"error": "internal_error", "detail": str(exc)})

    def log_message(self, fmt: str, *args) -> None:
        try:
            status = int(args[1]) if len(args) > 1 else 0
        except (TypeError, ValueError):
            status = 0
        if status >= 400:
            super().log_message(fmt, *args)


class SessionMonitor:
    """页面心跳监控：浏览器标签页关闭后，空闲超时自动停掉本地 Web。"""

    def __init__(self, server: ThreadingHTTPServer, timeout: float,
                 leave_grace: float = 5.0):
        self.server = server
        self.timeout = max(1.0, float(timeout))
        self.leave_grace = max(1.0, float(leave_grace))
        self.last_seen: float | None = None
        self.left_at: float | None = None
        self.expired = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def ping(self) -> None:
        self.last_seen = time.monotonic()
        self.left_at = None

    def leave(self) -> None:
        """pagehide 时标记离开；新页面加载的 ping 会取消它。"""
        self.left_at = time.monotonic()

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="web-session-monitor",
                                        daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)

    def _run(self) -> None:
        while not self._stop.wait(1.0):
            now = time.monotonic()
            if self.left_at is not None:
                if now - self.left_at < self.leave_grace:
                    continue
                self._expire()
                return
            if self.last_seen is None:
                continue
            if now - self.last_seen < self.timeout:
                continue
            self._expire()
            return

    def _expire(self) -> None:
        self.expired = True
        self.server.shutdown()


def stop_process(pid: int) -> None:
    """停止由本地启动脚本交给 Web 托管的 M1 进程。"""
    if pid <= 0:
        return
    try:
        if os.name == "nt":
            # taskkill 在中文 Windows 上输出 GBK；不要让本地化输出解码失败。
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=10)
        else:
            os.kill(pid, signal.SIGTERM)
    except (OSError, subprocess.SubprocessError):
        logging.getLogger(__name__).warning("cannot stop M1 pid=%s", pid)


def make_server(port: int, service: LocalTaskService,
                session_monitor: SessionMonitor | None = None) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {
        "service": service, "session_monitor": session_monitor,
    })
    return ThreadingHTTPServer(("127.0.0.1", int(port)), handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bandi-local-web")
    parser.add_argument("--port", type=int, default=18888)
    parser.add_argument("--provider", choices=["ollama", "openai"], default="ollama")
    parser.add_argument("--api-key-env", default="OPENAI_API_KEY",
                        help="openai provider 的密钥环境变量名")
    parser.add_argument("--model", default="")
    parser.add_argument("--base-url", default="")
    parser.add_argument("--model-timeout", type=float, default=180)
    parser.add_argument("--m1-mode", choices=["stub", "http"], default=config.M1_MODE)
    parser.add_argument("--max-turns", type=int, default=12)
    parser.add_argument("--exit-on-idle", type=float, default=0,
                        help="浏览器心跳停止多少秒后退出；0 表示不自动退出")
    parser.add_argument("--page-close-grace", type=float, default=5,
                        help="收到 pagehide 后多少秒退出，默认 5 秒")
    parser.add_argument("--m1-pid", type=int, default=0,
                        help="Web 退出时一并停止的 M1 进程 PID（仅限本脚本启动的 M1）")
    args = parser.parse_args(argv)

    if args.m1_mode == "http" and not config.M1_TOKEN:
        raise SystemExit("BANDI_M1_TOKEN is required when --m1-mode http is used")

    model = args.model or ("deepseek-chat" if args.provider == "openai" else "qwen3:4b")
    base_url = args.base_url or (
        "https://api.deepseek.com" if args.provider == "openai"
        else "http://127.0.0.1:11434/v1"
    )
    provider = None
    if args.provider == "openai":
        try:
            provider = build_provider(
                args.provider, model=model, base_url=base_url,
                timeout=args.model_timeout, api_key_env=args.api_key_env,
            )
        except ProviderError as exc:
            raise SystemExit(str(exc)) from exc
    config.ensure_dirs()
    service = LocalTaskService(
        model=model, base_url=base_url, m1_mode=args.m1_mode,
        max_turns=args.max_turns, provider=provider,
        provider_name=args.provider,
    )
    server = make_server(args.port, service)
    monitor = None
    if args.exit_on_idle > 0:
        monitor = SessionMonitor(server, args.exit_on_idle,
                                 leave_grace=args.page_close_grace)
        server.RequestHandlerClass.session_monitor = monitor
        monitor.start()
    print(f"bandi local web: http://127.0.0.1:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if monitor is not None:
            monitor.stop()
        server.server_close()
        if monitor is not None and monitor.expired:
            # 页面已关闭：最多等 3 秒让任务收尾，然后强制退出，
            # 避免 SQLite/线程收尾把隐藏进程继续留在后台占用内存。
            closer = threading.Thread(target=service.close, name="web-final-close",
                                      kwargs={"timeout": 2}, daemon=True)
            closer.start()
            closer.join(timeout=3)
            if args.m1_pid:
                stop_process(args.m1_pid)
            os._exit(0)
        service.close()
        if args.m1_pid:
            stop_process(args.m1_pid)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
