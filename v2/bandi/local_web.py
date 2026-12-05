"""本地 Web 控制台：替代飞书的单机入口。

- 只监听 127.0.0.1，不暴露公网；
- 任务提交/状态/结果都在本机页面；
- 默认只读，勾选“允许写文件/跑测试”才开放 fs.write/shell.test/http.get；
- 危险工具仍不在本机控制台开放，避免绕过审批。
"""

from __future__ import annotations

import argparse
import json
import threading
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import config
from .local_agent import run_task

WEB_ROOT = Path(__file__).with_name("web")
MAX_TASK_CHARS = 4000


class LocalTaskService:
    def __init__(self, *, runner=run_task, model: str = "qwen3:4b",
                 base_url: str = "http://127.0.0.1:11434/v1",
                 m1_mode: str = config.M1_MODE, max_turns: int = 6,
                 max_workers: int = 2):
        self.runner = runner
        self.model = model
        self.base_url = base_url
        self.m1_mode = m1_mode
        self.max_turns = max_turns
        self._slots = threading.Semaphore(max_workers)
        self._lock = threading.RLock()
        self._tasks: dict[str, dict] = {}

    def submit(self, task: str, *, write: bool = False) -> dict:
        text = str(task or "").strip()
        if not text:
            raise ValueError("task is required")
        if len(text) > MAX_TASK_CHARS:
            raise ValueError(f"task exceeds {MAX_TASK_CHARS} chars")
        task_id = f"task-{uuid.uuid4().hex[:12]}"
        record = {
            "id": task_id,
            "task": text,
            "write": bool(write),
            "status": "queued",
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "started_at": None,
            "finished_at": None,
            "result": None,
            "error": None,
        }
        with self._lock:
            self._tasks[task_id] = record
        threading.Thread(target=self._work, args=(task_id,),
                         name=f"local-task-{task_id}", daemon=True).start()
        return self.get(task_id)

    def _work(self, task_id: str) -> None:
        with self._slots:
            with self._lock:
                record = self._tasks[task_id]
                record["status"] = "running"
                record["started_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
            try:
                result = self.runner(
                    task=record["task"],
                    model=self.model,
                    base_url=self.base_url,
                    m1_mode=self.m1_mode,
                    write=record["write"],
                    max_turns=self.max_turns,
                )
                status = str(result.get("status") or "failed")
                with self._lock:
                    record["result"] = result
                    record["status"] = status
                    record["error"] = None
            except Exception as exc:  # noqa: BLE001 - 单任务失败不能拖垮服务
                with self._lock:
                    record["status"] = "error"
                    record["error"] = f"{type(exc).__name__}: {exc}"
            finally:
                with self._lock:
                    record["finished_at"] = datetime.now().astimezone().isoformat(timespec="seconds")

    def list(self) -> list[dict]:
        with self._lock:
            items = sorted(self._tasks.values(), key=lambda item: item["created_at"], reverse=True)
            return [{
                "id": item["id"],
                "task": item["task"],
                "write": item["write"],
                "status": item["status"],
                "created_at": item["created_at"],
                "finished_at": item["finished_at"],
            } for item in items]

    def get(self, task_id: str) -> dict:
        with self._lock:
            if task_id not in self._tasks:
                raise KeyError(task_id)
            return json.loads(json.dumps(self._tasks[task_id], ensure_ascii=False))

    def health(self) -> dict:
        return {"status": "ok", "mode": "local", "model": self.model,
                "m1_mode": self.m1_mode, "service": "bandi-local-web"}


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
        if self.path.split("?", 1)[0] != "/api/tasks":
            return self._json(404, {"error": "not_found"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 64 * 1024:
                raise ValueError("invalid body size")
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(body, dict):
                raise ValueError("body must be an object")
            task = body.get("task")
            write = bool(body.get("write", False))
            record = self.service.submit(str(task or ""), write=write)
            return self._json(202, record)
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return self._json(400, {"error": str(exc)})

    def log_message(self, fmt: str, *args) -> None:
        # 只保留启动/错误，避免每个轮询请求刷屏
        if args and str(args[1]) >= "400":
            super().log_message(fmt, *args)


def make_server(port: int, service: LocalTaskService) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"service": service})
    return ThreadingHTTPServer(("127.0.0.1", int(port)), handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bandi-local-web")
    parser.add_argument("--port", type=int, default=18888)
    parser.add_argument("--model", default="qwen3:4b")
    parser.add_argument("--base-url", default="http://127.0.0.1:11434/v1")
    parser.add_argument("--m1-mode", choices=["stub", "http"], default=config.M1_MODE)
    parser.add_argument("--max-turns", type=int, default=6)
    args = parser.parse_args(argv)

    config.ensure_dirs()
    service = LocalTaskService(model=args.model, base_url=args.base_url,
                               m1_mode=args.m1_mode, max_turns=args.max_turns)
    server = make_server(args.port, service)
    print(f"bandi local web: http://127.0.0.1:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
