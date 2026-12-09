"""自开发 runner：隔离 worktree → AgentLoop 改代码 → 测试 → 审查 → 补丁。

安全边界：
- 只在 `git worktree` 临时副本里写，主工作区不变；
- 只开放 fs.read/fs.list/fs.write/shell.test/git.status，不开放删除/shell.exec；
- 不自动 commit、不自动 apply，补丁留给人工审阅；
- 审查或测试失败，M1 run 落 failed/degraded，不冒充成功。
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from .. import config
from ..m1client import make_client
from ..worker.loop import AgentConfig
from ..worker.providers.ollama import OllamaProvider
from ..worker.runner import run_agent_task
from ..worker.tools.executor import ToolExecutor
from .review import Finding, ReviewReport, review_repository, write_report
from .workspace import capture_changes, create_worktree, remove_worktree

SELFDEV_TOOLS = {"fs.read", "fs.list", "fs.write", "shell.test", "git.status"}
SELFDEV_HYDRATE = ("tools/apache-maven-3.9.9",)

SELFDEV_SYSTEM_PROMPT = """你是小臭屋的自开发工程师，在隔离的 git worktree 中工作。
你的任务不是“给建议”，而是做出最小、可测试、可审查的代码改动。

硬性规则：
1. 只修改当前工作区内的文件；绝对不要碰 .git、var、.env、密钥文件。
2. 不执行 git commit / git checkout / git reset / git clean；不安装依赖；不访问外网。
3. 先读项目结构和相关代码/测试，再改；改动尽量小，不做无关重构。
4. 改完必须运行相关测试（pytest / mvn）并等待真实结果；不要编造测试通过。
5. 不删除文件，不调用 shell.exec、fs.delete、mail.send、db.drop。
6. 完成后用简洁中文说明：改了哪些文件、为什么改、测试命令与结果、还有什么风险。
7. 如果需求无法在现有边界内完成，直接说明阻塞点，不要假装完成。
8. 必须实际调用 fs.write 写入文件；只在回复里贴代码、或声称“已修改”但没有工具写入，视为未完成。
9. 需要读取或写入文件时，必须发起真实的 tool_calls；不要把 {"tool_calls": ...} 写在回答正文里，也不要等待用户提供文件内容。
10. 工具调用是你自己的动作；项目文件就在当前工作区，先自己调用 fs.list/fs.read 查看。
11. shell.test 的工作目录就是当前 worktree 根目录；命令必须是单条命令，禁止使用 cd、&&、||、管道、重定向、set/export 等 shell 语法。Python 测试直接用 `python -m pytest -q v2/tests/test_ids.py` 或 `python -m pytest -q`，Maven 用 `mvn -f m1/pom.xml -B test`。
12. 相关测试通过后立即停止调用工具，用最终回答总结改动与测试结果；不要反复运行已经通过的测试，也不要为了确认路径再执行 pwd、collect-only 或目录探测。
13. fs.read 单次最多返回 2000 字节；如果 metadata.truncated 为 true，必须用 offset=metadata.next_offset 继续读，直到读完。禁止用 shell.test 的 python -c 读文件，也不要因为一次 read 不完整就重复读同一个 offset。
14. shell.test 返回 ok=true、metadata.returncode=0 且 output 含 passed 时，测试已经通过；立即停止，不得再运行同一文件、-k、--tb、--no-header 等变体。只有失败时才允许改代码或重跑。
"""


class SelfDevError(RuntimeError):
    pass


def _task_id() -> str:
    return f"sd-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run_selfdev(*, requirement: str, root: str | Path = config.ROOT,
                model: str = "qwen3:4b",
                base_url: str = "http://127.0.0.1:11434/v1",
                m1_mode: str = config.M1_MODE, client=None,
                provider=None, max_turns: int = 16,
                max_history_chars: int = 16_000, max_output_chars: int = 6_000,
                budget_micro_usd: int = config.DEFAULT_BUDGET_MICRO_USD,
                task_id: str | None = None, run_tests: bool = True,
                timeout: float = 180.0, run_dir: str | Path | None = None,
                worktree_base: str | Path | None = None,
                reviewer=review_repository,
                on_run=None,
                cancel_event: threading.Event | None = None) -> dict[str, Any]:
    """执行一次自开发。返回结构化结果；所有产物落在 var/selfdev/runs/<task_id>/。"""
    text = str(requirement or "").strip()
    if not text:
        raise SelfDevError("requirement is required")
    task_id = task_id or _task_id()
    run_dir = Path(run_dir) if run_dir is not None else config.VAR / "selfdev" / "runs" / task_id
    run_dir.mkdir(parents=True, exist_ok=True)
    client = client or make_client(m1_mode)
    worktree = create_worktree(root, task_id, base_dir=worktree_base,
                               hydrate=SELFDEV_HYDRATE)
    run_id: str | None = None
    started = False
    run_closed = False
    result = None
    changes = None
    report: ReviewReport | None = None
    summary: dict[str, Any] | None = None
    final_outcome = "failed"
    try:
        suffix = f"{time.time_ns()}-{uuid.uuid4().hex[:8]}"
        run = client.create_run(
            idempotency_key=f"selfdev-{suffix}",
            dispatch_id=f"selfdev-{suffix}",
            assignee="selfdev",
            capability_tier=1,
            budget_micro_usd=budget_micro_usd,
            source="desktop",
        )
        run_id = str(run["run_id"])
        if on_run is not None:
            on_run(run_id)
        client.start_run(run_id, f"start-{run_id}", reserve_micro_usd=budget_micro_usd)
        started = True

        executor = ToolExecutor(
            worktree,
            deny=[".git", "var", ".env"],
            command_allow={"python", "python.exe", "python3", "pytest", "mvn", "mvn.cmd", "git"},
            timeout=timeout,
        )
        provider = provider or OllamaProvider(model=model, base_url=base_url)
        prompt = (
            f"需求：{text}\n\n"
            f"工作区：{worktree}\n"
            "请先自己调用 fs.list/fs.read 查看项目结构、README、相关代码和测试，再改代码；"
            "fs.read 超过 2000 字节时按 metadata.next_offset 继续读，不要用 shell 读文件；"
            "不要要求用户提供文件内容，也不要把 tool_calls 写成正文。"
            "必须调用 fs.write 实际写入文件；只描述改动不算完成。"
            "改完运行相关测试，并说明改动与风险。不要提交、不要改主工作区。"
            "shell.test 已在 worktree 根目录执行，不要用 cd/&&/管道；测试通过后立即总结，不要反复跑同一测试。"
        )
        config_ = AgentConfig(max_turns=max_turns, system_prompt=SELFDEV_SYSTEM_PROMPT,
                              allowed_tools=set(SELFDEV_TOOLS),
                              recover_text_tool_calls=True,
                              max_history_chars=max_history_chars,
                              max_output_chars=max_output_chars)

        def run_agent(prompt_text: str):
            return run_agent_task(
                provider=provider, executor=executor, client=client, run_id=run_id,
                task_text=prompt_text,
                boundary={"allow": ["."], "deny": [".git", "var", ".env"]},
                config=config_,
                cancel_event=cancel_event,
            )

        def cancelled_summary(current) -> dict[str, Any]:
            payload = {
                "status": "cancelled",
                "mode": "develop",
                "task_id": task_id,
                "run_id": run_id,
                "requirement": text,
                "worktree": str(worktree),
                "patch_path": None,
                "diff_stat": "",
                "changed_files": [],
                "review": None,
                "content": "",
                "error": "cancelled",
                "usage": current.to_dict()["usage"],
                "agent": {"reason_kind": current.reason_kind,
                          "outcome": current.outcome},
            }
            _write_json(run_dir / "agent.json", {
                "run_id": run_id, "task_id": task_id, "requirement": text,
                "result": current.to_dict(),
            })
            _write_json(run_dir / "result.json", payload)
            return payload

        result = run_agent(prompt)
        if result.reason_kind == "approval_required":
            client.cancel_run(run_id, f"cancel-{run_id}", reason="selfdev_approval_not_supported")
            run_closed = True
            raise SelfDevError("自开发只允许安全工具，不应触发审批；已取消 M1 run")
        if result.reason_kind == "cancelled" or (cancel_event is not None and cancel_event.is_set()):
            run_closed = True
            return cancelled_summary(result)

        changes = capture_changes(worktree, output_dir=run_dir)
        if result.outcome == "succeeded" and not changes.changed_files:
            # 小模型有时只读文件或只输出代码块，不会主动写入。给它一次明确的纠正轮，
            # 避免把“能生成代码但没落盘”误判成整个流程不可用。
            first = result
            repair_prompt = (
                f"需求：{text}\n\n工作区：{worktree}\n"
                "你上一轮没有向工作区写入任何文件：要么只读取了文件，要么只在回答里贴了代码。"
                "这是无效的。现在必须立即调用 fs.write 写入最小、可测试的改动，"
                "不要输出 {\"tool_calls\": ...} 文本，不要等待用户，也不要重复读取已经读过的文件。"
                "写完后再运行相关测试。"
            )
            result = run_agent(repair_prompt)
            if result.reason_kind == "approval_required":
                client.cancel_run(run_id, f"cancel-{run_id}", reason="selfdev_approval_not_supported")
                run_closed = True
                raise SelfDevError("自开发只允许安全工具，不应触发审批；已取消 M1 run")
            if result.reason_kind == "cancelled" or (cancel_event is not None and cancel_event.is_set()):
                run_closed = True
                return cancelled_summary(result)
            result.usage.prompt_tokens += first.usage.prompt_tokens
            result.usage.completion_tokens += first.usage.completion_tokens
            result.usage.cost_micro_usd += first.usage.cost_micro_usd
            result.events = list(first.events) + [
                {"type": "retry", "reason": "no_file_changes"}
            ] + list(result.events)
            changes = capture_changes(worktree, output_dir=run_dir)
        if changes.changed_files:
            report = reviewer(worktree, run_tests=run_tests, timeout=timeout)
        else:
            # 没有改动时不跑测试，避免把“环境缺依赖”误报成“代码审查失败”。
            report = reviewer(worktree, run_tests=False, timeout=timeout)
            report.findings.append(Finding(
                "warn", "no-changes", ".", 1,
                "Agent 完成但没有产生文件改动；不会判为成功",
            ))
            report.changed_files = []
        write_report(report, run_dir)
        error_text = result.error
        if cancel_event is not None and cancel_event.is_set():
            final_outcome = "cancelled"
            error_text = "cancelled"
            run_closed = True
        elif result.outcome == "succeeded" and not changes.changed_files:
            final_outcome = "degraded"
            if result.attempts:
                error_text = "agent produced no file changes"
            else:
                error_text = "agent produced no file changes; no tool calls were made"
        elif result.reason_kind == "max_turns" and changes.changed_files and report.ok:
            # 模型已经写入并通过审查，只是没有余量做最后总结；补丁仍然可用，但不能冒充完整成功。
            final_outcome = "degraded"
            error_text = "max turns reached after file changes; review passed"
        elif result.outcome == "succeeded" and report.ok:
            final_outcome = "succeeded"
        elif result.outcome == "succeeded":
            final_outcome = "degraded"
        _write_json(run_dir / "agent.json", {
            "run_id": run_id, "task_id": task_id, "requirement": text,
            "result": result.to_dict(),
        })
        summary = {
            "status": final_outcome,
            "mode": "develop",
            "task_id": task_id,
            "run_id": run_id,
            "requirement": text,
            "worktree": str(worktree),
            "patch_path": changes.patch_path,
            "diff_stat": changes.diff_stat,
            "changed_files": changes.changed_files,
            "review": report.to_dict(),
            "content": result.final_content,
            "error": error_text,
            "usage": result.to_dict()["usage"],
            "agent": {"reason_kind": result.reason_kind, "outcome": result.outcome},
        }
        _write_json(run_dir / "result.json", summary)
        return summary
    except Exception:
        if run_id is None:
            # 还没创建 M1 run 就失败：不留下无主 worktree。
            try:
                remove_worktree(root, worktree)
            except Exception:
                pass
        raise
    finally:
        if run_id is not None and not run_closed:
            try:
                if not started:
                    # create 成功但 start 失败时，先以 reserve=0 进入 running，再失败收尾。
                    client.start_run(run_id, f"recover-start-{run_id}", reserve_micro_usd=0)
                client.finish_run(
                    run_id, f"finish-{run_id}", final_outcome,
                    min(
                        max(0, int(getattr(getattr(result, "usage", None), "cost_micro_usd", 0) or 0)),
                        max(0, int(budget_micro_usd)),
                    ),
                    list(getattr(result, "attempts", []) or []) if result else [],
                )
            except Exception as exc:  # noqa: BLE001 - 收尾失败要落到结果，不能冒充成功
                if summary is not None:
                    summary["status"] = "degraded"
                    existing = str(summary.get("error") or "").strip()
                    finish_error = f"m1 finish failed: {type(exc).__name__}: {exc}"
                    summary["error"] = f"{existing}; {finish_error}" if existing else finish_error
                    try:
                        _write_json(run_dir / "result.json", summary)
                    except Exception:
                        pass
