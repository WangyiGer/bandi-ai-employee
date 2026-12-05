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
import sqlite3
import threading
import time
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import config
from .errors import ConflictError, M1InteractionError
from .local_agent import resume_task, run_task
from .m1client import make_client
from .selfdev.agent import run_selfdev
from .selfdev.review import review_repository
from .worker.providers.base import ProviderError
from .worker.providers.factory import build_provider, probe_provider
from .worker.providers.ollama import probe_model

WEB_ROOT = Path(__file__).with_name("web")
MAX_TASK_CHARS = 4000


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class TaskStore:
    def __init__(self, path: str | Path):
        self.path = path
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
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
                error TEXT
            )"""
        )
        columns = {row[1] for row in self.conn.execute("PRAGMA table_info(tasks)")}
        if "mode" not in columns:
            self.conn.execute("ALTER TABLE tasks ADD COLUMN mode TEXT NOT NULL DEFAULT 'task'")
        self.conn.commit()

    def create(self, record: dict) -> None:
        self.conn.execute(
            """INSERT INTO tasks
               (id, task, mode, write, dangerous, status, created_at, started_at, finished_at,
                run_id, result_json, error)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (record["id"], record["task"], record.get("mode", "task"),
             int(record["write"]), int(record["dangerous"]),
             record["status"], record["created_at"], record.get("started_at"),
             record.get("finished_at"), record.get("run_id"),
             json.dumps(record.get("result"), ensure_ascii=False)
             if record.get("result") is not None else None,
             record.get("error")),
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
        self.conn.execute(f"UPDATE tasks SET {', '.join(pairs)} WHERE id = ?", values)
        self.conn.commit()

    def get(self, task_id: str) -> dict:
        row = self.conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise KeyError(task_id)
        record = dict(row)
        record["write"] = bool(record["write"])
        record["dangerous"] = bool(record["dangerous"])
        record["result"] = (json.loads(record.pop("result_json"))
                            if record.get("result_json") else None)
        return record

    def list(self) -> list[dict]:
        rows = self.conn.execute(
            """SELECT id, task, mode, write, dangerous, status, created_at, finished_at, run_id
               FROM tasks ORDER BY created_at DESC, id DESC"""
        ).fetchall()
        return [{
            "id": row["id"], "task": row["task"], "mode": row["mode"],
            "write": bool(row["write"]),
            "dangerous": bool(row["dangerous"]), "status": row["status"],
            "created_at": row["created_at"], "finished_at": row["finished_at"],
            "run_id": row["run_id"],
        } for row in rows]

    def mark_stale(self) -> None:
        """服务重启时只处理明确中断的 queued/running；等待审批的保留。"""
        self.conn.execute(
            """UPDATE tasks SET status = 'error', error = 'service_restarted',
               finished_at = ? WHERE status IN ('queued', 'running')""",
            (_now(),),
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()


class LocalTaskService:
    def __init__(self, *, runner=run_task, resumer=resume_task,
                 reviewer=review_repository, developer=run_selfdev,
                 model: str = "qwen3:4b",
                 base_url: str = "http://127.0.0.1:11434/v1",
                 m1_mode: str = config.M1_MODE, max_turns: int = 12,
                 max_workers: int = 2, db_path: str | Path | None = None,
                 client=None, provider=None, provider_name: str = "ollama"):
        self.runner = runner
        self.resumer = resumer
        self.reviewer = reviewer
        self.developer = developer
        self.model = model
        self.base_url = base_url
        self.m1_mode = m1_mode
        self.max_turns = max_turns
        self.provider = provider
        self.provider_name = provider_name
        self._slots = threading.Semaphore(max_workers)
        self._lock = threading.RLock()
        self._approval_inflight: set[str] = set()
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
        for summary in self.store.list():
            if summary["status"] not in ("queued", "running"):
                continue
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

    def submit(self, task: str, *, mode: str = "task", write: bool = False,
               dangerous: bool = False) -> dict:
        text = str(task or "").strip()
        if not text:
            raise ValueError("task is required")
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
        }
        with self._lock:
            self.store.create(record)
        threading.Thread(target=self._work, args=(task_id,),
                         name=f"local-task-{task_id}", daemon=True).start()
        return self.get(task_id)

    def _work(self, task_id: str) -> None:
        with self._slots:
            with self._lock:
                record = self.store.get(task_id)
                self.store.update(task_id, status="running", started_at=_now())
            try:
                def persist_run(run_id: str) -> None:
                    with self._lock:
                        self.store.update(task_id, run_id=run_id)

                if record["mode"] == "review":
                    report = self.reviewer(root=config.ROOT, run_tests=True)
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
                    )
                else:
                    result = self.runner(
                        task=record["task"], model=self.model, base_url=self.base_url,
                        m1_mode=self.m1_mode, write=record["write"],
                        dangerous=record["dangerous"], max_turns=self.max_turns,
                        client=self.client, on_run=persist_run,
                        provider=self.provider,
                    )
                self._save_result(task_id, result)
            except Exception as exc:  # noqa: BLE001 - 单任务失败不能拖垮服务
                with self._lock:
                    self.store.update(task_id, status="error",
                                      error=f"{type(exc).__name__}: {exc}",
                                      finished_at=_now())

    def _resume(self, task_id: str) -> None:
        with self._slots:
            record = self.get(task_id)
            result = record.get("result") or {}
            pending = result.get("pending") or {}
            try:
                output = self.resumer(
                    task=record["task"], run_id=record.get("run_id") or result.get("run_id"),
                    pending=pending, model=self.model, base_url=self.base_url,
                    m1_mode=self.m1_mode, write=record["write"],
                    dangerous=record["dangerous"], max_turns=self.max_turns,
                    client=self.client, provider=self.provider,
                )
                self._save_result(task_id, output)
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    self.store.update(task_id, status="error",
                                      error=f"{type(exc).__name__}: {exc}",
                                      finished_at=_now())

    def _save_result(self, task_id: str, result: dict) -> None:
        status = str(result.get("status") or "failed")
        error = result.get("error") or None
        if status == "succeeded":
            error = None
        with self._lock:
            self.store.update(
                task_id, status=status,
                run_id=result.get("run_id"),
                result_json=json.dumps(result, ensure_ascii=False),
                error=error,
                finished_at=None if status in ("queued", "running", "waiting_approval") else _now(),
            )

    def approve(self, task_id: str, decision: str, *, operator: str = "local-ui") -> dict:
        if decision not in ("approved", "rejected"):
            raise ValueError("decision must be approved or rejected")
        with self._lock:
            record = self.store.get(task_id)
            if record["status"] != "waiting_approval":
                raise ValueError("task is not waiting for approval")
            result = record.get("result") or {}
            pending = result.get("pending") or {}
            run_id = record.get("run_id") or result.get("run_id")
            approval_id = pending.get("approval_id")
            if not run_id or not approval_id:
                raise ValueError("task is missing run_id/approval_id")
            if task_id in self._approval_inflight:
                raise ValueError("approval is already being processed")
            # 只保护本地状态读取/去重；M1 网络调用放到锁外，避免慢请求阻塞所有任务。
            self._approval_inflight.add(task_id)
        key = f"local-approval-{task_id}-{uuid.uuid4().hex[:8]}"
        m1_decision = "approved" if decision == "approved" else "denied"
        resume = False
        try:
            try:
                self.client.resolve_approval(run_id, approval_id, m1_decision, operator, key)
            except ConflictError as exc:
                if exc.code != "approval_expired":
                    raise
                with self._lock:
                    result["status"] = "cancelled"
                    result["error"] = "审批超时，M1 已取消；危险工具未执行"
                    self.store.update(task_id, status="cancelled",
                                      result_json=json.dumps(result, ensure_ascii=False),
                                      error="审批超时，任务已取消", finished_at=_now())
                return self.get(task_id)
            with self._lock:
                if decision == "rejected":
                    result["status"] = "cancelled"
                    result["error"] = "审批已拒绝，危险工具未执行"
                    self.store.update(task_id, status="cancelled",
                                      result_json=json.dumps(result, ensure_ascii=False),
                                      error=result["error"], finished_at=_now())
                    return self.get(task_id)
                self.store.update(task_id, status="running")
                resume = True
            return self.get(task_id)
        finally:
            with self._lock:
                self._approval_inflight.discard(task_id)
            if resume:
                threading.Thread(target=self._resume, args=(task_id,),
                                 name=f"local-resume-{task_id}", daemon=True).start()

    def list(self) -> list[dict]:
        with self._lock:
            return self.store.list()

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

    def health(self) -> dict:
        dependencies = self._dependencies()
        degraded = not dependencies["model_ready"] or dependencies["m1_ready"] is False
        return {"status": "degraded" if degraded else "ok", "mode": "local",
                "model": self.model, "provider": self.provider_name,
                "m1_mode": self.m1_mode,
                "service": "bandi-local-web", "recovered": self.recovery.get("count", 0),
                **dependencies}

    def close(self) -> None:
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

    def _html(self, status: int) -> None:
        body = (WEB_ROOT / "index.html").read_bytes()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            return self._html(200)
        if path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return None
        if path == "/api/health":
            return self._json(200, self.service.health())
        if path == "/api/tasks":
            return self._json(200, {"tasks": self.service.list()})
        if path.startswith("/api/tasks/"):
            task_id = path.rsplit("/", 1)[-1]
            try:
                return self._json(200, self.service.get(task_id))
            except KeyError:
                return self._json(404, {"error": "task_not_found"})
        return self._json(404, {"error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 256 * 1024:
                raise ValueError("invalid body size")
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(body, dict):
                raise ValueError("body must be an object")
            if path == "/api/tasks":
                record = self.service.submit(
                    str(body.get("task") or ""),
                    mode=str(body.get("mode") or "task"),
                    write=bool(body.get("write", False)),
                    dangerous=bool(body.get("dangerous", False)),
                )
                return self._json(202, record)
            if path.startswith("/api/tasks/") and path.endswith("/approve"):
                task_id = path.split("/")[3]
                return self._json(200, self.service.approve(
                    task_id, str(body.get("decision") or "")))
            return self._json(404, {"error": "not_found"})
        except KeyError:
            return self._json(404, {"error": "task_not_found"})
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return self._json(400, {"error": str(exc)})
        except M1InteractionError as exc:
            return self._json(502, {"error": "m1_error", "detail": str(exc)})
        except Exception as exc:  # noqa: BLE001 - 保证 HTTP 连接不会半途断开
            return self._json(500, {"error": "internal_error", "detail": str(exc)})

    def log_message(self, fmt: str, *args) -> None:
        if args and str(args[1]) >= "400":
            super().log_message(fmt, *args)


def make_server(port: int, service: LocalTaskService) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"service": service})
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
    args = parser.parse_args(argv)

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
    print(f"bandi local web: http://127.0.0.1:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        service.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
