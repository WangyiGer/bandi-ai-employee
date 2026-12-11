"""本机真实 Agent 冒烟：Ollama / OpenAI 兼容 provider + ToolExecutor + M1 ToolPolicy。

默认不依赖飞书，使用本机 Ollama；显式选择 openai 时从环境变量读 key。
默认只读；需要写文件/跑测试时显式加 `--write`。
危险工具（fs.delete/shell.exec/mail.send/db.drop）仍会要求审批；本 CLI 不自动审批。
"""

from __future__ import annotations

import argparse
import json
import threading
import time
import uuid

from . import config
from .m1client import HttpM1Client, StubM1Client
from .trace import TraceRecorder
from .worker.loop import AgentConfig, AgentLoop
from .worker.providers.base import ProviderError
from .worker.providers.factory import build_provider
from .worker.providers.ollama import OllamaProvider
from .worker.runner import M1ToolGate, run_agent_task
from .worker.tools.executor import ToolExecutor

READ_TOOLS = {"fs.read", "fs.list", "git.status"}
WRITE_TOOLS = READ_TOOLS | {"fs.write", "shell.test", "http.get"}
DANGEROUS_TOOLS = {"fs.delete", "shell.exec", "mail.send", "db.drop"}


def _capability_tier(*, write: bool, dangerous: bool) -> int:
    """M1 契约：fs.delete/shell.exec 等危险工具至少 tier 2。"""
    if dangerous:
        return 2
    return 1 if write else 0


def _client(mode: str):
    return HttpM1Client() if mode == "http" else StubM1Client()


def _executor() -> ToolExecutor:
    return ToolExecutor(
        config.ROOT,
        deny=[".git", "var", ".env", "tools/apache-maven-3.9.9"],
        command_allow={"python", "python.exe", "python3", "pytest", "mvn", "mvn.cmd", "git"},
        http_allow=list(config.HTTP_ALLOW),
        timeout=120,
    )


def _close_run(client, run_id: str, *, started: bool) -> None:
    """本机任务异常退出时尽量收掉 M1 run，避免一直占预算。"""
    if not started:
        # create 成功但 start 失败：先以 reserve=0 进入 running，再 finish。
        try:
            client.start_run(run_id, f"recover-start-{run_id}", reserve_micro_usd=0)
        except Exception:  # noqa: BLE001 - 收尾失败不能盖掉原始异常
            pass
    try:
        client.finish_run(run_id, f"recover-finish-{run_id}", "failed", 0, [])
    except Exception:  # noqa: BLE001
        pass


def _output(client, run_id: str, result, *,
            budget_micro_usd: int | None = None) -> dict:
    if result.reason_kind == "approval_required":
        return {
            "run_id": run_id,
            "status": "waiting_approval",
            "reason": result.reason_kind,
            "pending": result.pending,
            "result": result.to_dict(),
            "exit_code": 2,
        }
    if result.reason_kind == "cancelled":
        # M1 已由取消接口推进到 cancelled/outcome_unknown；这里不能再 finish，
        # 否则会把终止态改成非法转移或覆盖真实结果。
        return {
            "run_id": run_id,
            "status": "cancelled",
            "reason": result.reason_kind,
            "content": "",
            "attempts": result.attempts,
            "usage": result.to_dict()["usage"],
            "error": "cancelled",
            "exit_code": 1,
        }
    charge = max(0, int(getattr(result.usage, "cost_micro_usd", 0) or 0))
    if budget_micro_usd is not None:
        charge = min(charge, max(0, int(budget_micro_usd)))
    finish = client.finish_run(run_id, f"finish-{run_id}", result.outcome, charge, result.attempts)
    return {
        "run_id": run_id,
        "status": finish.get("status", result.outcome),
        "reason": result.reason_kind,
        "content": result.final_content,
        "attempts": result.attempts,
        "usage": result.to_dict()["usage"],
        "charged_micro_usd": charge,
        "error": result.error,
        "exit_code": 0 if result.outcome == "succeeded" else 1,
    }


def run_task(*, task: str, model: str = "qwen3:4b",
             base_url: str = "http://127.0.0.1:11434/v1",
             m1_mode: str = config.M1_MODE, write: bool = False,
             max_turns: int = 12, budget: int = config.DEFAULT_BUDGET_MICRO_USD,
             client=None, dangerous: bool = False, on_run=None,
             provider=None, cancel_event: threading.Event | None = None) -> dict:
    config.ensure_dirs()
    client = client or _client(m1_mode)
    suffix = f"{time.time_ns()}-{uuid.uuid4().hex[:8]}"
    run_id: str | None = None
    started = False
    completed = False
    try:
        run = client.create_run(
            idempotency_key=f"local-{suffix}",
            dispatch_id=f"local-{suffix}",
            assignee="local-agent",
            capability_tier=_capability_tier(write=write, dangerous=dangerous),
            budget_micro_usd=budget,
        )
        run_id = str(run["run_id"])
        if on_run is not None:
            on_run(run_id)
        client.start_run(run_id, f"start-{run_id}", reserve_micro_usd=budget)
        started = True

        allowed = (DANGEROUS_TOOLS if dangerous else set()) | (WRITE_TOOLS if write else READ_TOOLS)
        provider = provider or OllamaProvider(model=model, base_url=base_url)
        result = run_agent_task(
            provider=provider,
            executor=_executor(),
            client=client,
            run_id=run_id,
            task_text=task,
            boundary={"allow": ["."], "deny": [".git", "var", ".env"]},
            config=AgentConfig(max_turns=max_turns, allowed_tools=allowed),
            cancel_event=cancel_event,
        )
        output = _output(client, run_id, result, budget_micro_usd=budget)
        completed = True
        return output
    except Exception:
        if run_id is not None and not completed:
            _close_run(client, run_id, started=started)
        raise


def resume_task(*, task: str, run_id: str, pending: dict, model: str = "qwen3:4b",
                base_url: str = "http://127.0.0.1:11434/v1",
                m1_mode: str = config.M1_MODE, write: bool = False,
                max_turns: int = 12, dangerous: bool = False, client=None,
                provider=None, cancel_event: threading.Event | None = None,
                budget_micro_usd: int | None = None) -> dict:
    """审批通过后从 pending 继续；M1 必须已经 resolve_approval(approved)。"""
    client = client or _client(m1_mode)
    allowed = (DANGEROUS_TOOLS if dangerous else set()) | (WRITE_TOOLS if write else READ_TOOLS)
    completed = False
    try:
        gate = M1ToolGate(client, run_id, approval_id=pending.get("approval_id"),
                          approval_tool=pending.get("tool"))
        loop = AgentLoop(
            provider or OllamaProvider(model=model, base_url=base_url),
            executor=_executor(),
            config=AgentConfig(max_turns=max_turns, allowed_tools=allowed),
            tool_gate=gate,
            tool_ack=gate.ack,
            cancel_event=cancel_event,
            trace=TraceRecorder(run_id, model=model),
        )
        result = loop.resume(pending, approval_id=pending.get("approval_id"))
        output = _output(client, run_id, result, budget_micro_usd=budget_micro_usd)
        completed = True
        return output
    except Exception:
        if not completed:
            _close_run(client, run_id, started=True)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bandi-local-agent")
    parser.add_argument("--task", required=True)
    parser.add_argument("--provider", choices=["ollama", "openai"], default="ollama")
    parser.add_argument("--api-key-env", default="OPENAI_API_KEY",
                        help="openai provider 的密钥环境变量名")
    parser.add_argument("--model", default="")
    parser.add_argument("--base-url", default="")
    parser.add_argument("--model-timeout", type=float, default=180)
    parser.add_argument("--m1-mode", choices=["stub", "http"], default=config.M1_MODE)
    parser.add_argument("--write", action="store_true", help="允许 fs.write/shell.test/http.get")
    parser.add_argument("--dangerous", action="store_true", help="允许危险工具，但会要求 M1 审批")
    parser.add_argument("--max-turns", type=int, default=12)
    parser.add_argument("--budget", type=int, default=config.DEFAULT_BUDGET_MICRO_USD)
    args = parser.parse_args(argv)

    model = args.model or ("deepseek-chat" if args.provider == "openai" else "qwen3:4b")
    base_url = args.base_url or (
        "https://api.deepseek.com" if args.provider == "openai"
        else "http://127.0.0.1:11434/v1"
    )
    try:
        provider = build_provider(
            args.provider, model=model, base_url=base_url,
            timeout=args.model_timeout, api_key_env=args.api_key_env,
        )
    except ProviderError as exc:
        raise SystemExit(str(exc)) from exc
    output = run_task(
        task=args.task, model=model, base_url=base_url,
        m1_mode=args.m1_mode, write=args.write, max_turns=args.max_turns,
        budget=args.budget, dangerous=args.dangerous, provider=provider,
    )
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return int(output.get("exit_code", 1))


if __name__ == "__main__":
    raise SystemExit(main())
