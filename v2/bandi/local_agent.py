"""本机真实 Agent 冒烟：Ollama + ToolExecutor + M1 ToolPolicy。

不依赖飞书和云端模型。默认只读；需要写文件/跑测试时显式加 `--write`。
危险工具（fs.delete/shell.exec/mail.send/db.drop）仍会要求审批；本 CLI 不自动审批。
"""

from __future__ import annotations

import argparse
import json
import time
import uuid

from . import config
from .m1client import HttpM1Client, StubM1Client
from .worker.loop import AgentConfig
from .worker.providers.ollama import OllamaProvider
from .worker.runner import run_agent_task
from .worker.tools.executor import ToolExecutor

READ_TOOLS = {"fs.read", "fs.list", "git.status"}
WRITE_TOOLS = READ_TOOLS | {"fs.write", "shell.test", "http.get"}


def _client(mode: str):
    return HttpM1Client() if mode == "http" else StubM1Client()


def run_task(*, task: str, model: str = "qwen3:4b",
             base_url: str = "http://127.0.0.1:11434/v1",
             m1_mode: str = config.M1_MODE, write: bool = False,
             max_turns: int = 6, budget: int = config.DEFAULT_BUDGET_MICRO_USD) -> dict:
    config.ensure_dirs()
    client = _client(m1_mode)
    suffix = f"{time.time_ns()}-{uuid.uuid4().hex[:8]}"
    run = client.create_run(
        idempotency_key=f"local-{suffix}",
        dispatch_id=f"local-{suffix}",
        assignee="local-agent",
        capability_tier=1 if write else 0,
        budget_micro_usd=budget,
    )
    run_id = str(run["run_id"])
    client.start_run(run_id, f"start-{run_id}", reserve_micro_usd=budget)

    allowed = WRITE_TOOLS if write else READ_TOOLS
    executor = ToolExecutor(
        config.ROOT,
        deny=[".git", "var", ".env", "tools/apache-maven-3.9.9"],
        command_allow={"python", "python.exe", "python3", "pytest", "mvn", "mvn.cmd", "git"},
        timeout=120,
    )
    provider = OllamaProvider(model=model, base_url=base_url)
    result = run_agent_task(
        provider=provider,
        executor=executor,
        client=client,
        run_id=run_id,
        task_text=task,
        boundary={"allow": ["."], "deny": [".git", "var", ".env"]},
        config=AgentConfig(max_turns=max_turns, allowed_tools=allowed),
    )

    if result.reason_kind == "approval_required":
        return {
            "run_id": run_id,
            "status": "waiting_approval",
            "reason": result.reason_kind,
            "pending": result.pending,
            "result": result.to_dict(),
            "exit_code": 2,
        }

    finish = client.finish_run(run_id, f"finish-{run_id}", result.outcome, 0, result.attempts)
    return {
        "run_id": run_id,
        "status": finish.get("status", result.outcome),
        "reason": result.reason_kind,
        "content": result.final_content,
        "attempts": result.attempts,
        "usage": result.to_dict()["usage"],
        "exit_code": 0 if result.outcome == "succeeded" else 1,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bandi-local-agent")
    parser.add_argument("--task", required=True)
    parser.add_argument("--model", default="qwen3:4b")
    parser.add_argument("--base-url", default="http://127.0.0.1:11434/v1")
    parser.add_argument("--m1-mode", choices=["stub", "http"], default=config.M1_MODE)
    parser.add_argument("--write", action="store_true", help="允许 fs.write/shell.test/http.get")
    parser.add_argument("--max-turns", type=int, default=6)
    parser.add_argument("--budget", type=int, default=config.DEFAULT_BUDGET_MICRO_USD)
    args = parser.parse_args(argv)

    output = run_task(
        task=args.task,
        model=args.model,
        base_url=args.base_url,
        m1_mode=args.m1_mode,
        write=args.write,
        max_turns=args.max_turns,
        budget=args.budget,
    )
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return int(output.get("exit_code", 1))


if __name__ == "__main__":
    raise SystemExit(main())
