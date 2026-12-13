from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from bandi.selfdev.agent import run_selfdev
from bandi.selfdev.__main__ import _build_provider
from bandi.selfdev.review import review_repository
from bandi.selfdev.workspace import (WorkspaceError, capture_changes,
                                     create_worktree, remove_worktree)
from bandi.worker.providers.base import ProviderResponse, ToolCall, Usage


def git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True,
                          text=True, encoding="utf-8")


def make_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    assert git(root, "init").returncode == 0
    assert git(root, "config", "user.email", "selfdev@example.test").returncode == 0
    assert git(root, "config", "user.name", "selfdev-test").returncode == 0
    (root / "v2" / "bandi").mkdir(parents=True)
    (root / "v2" / "bandi" / "ok.py").write_text("def add(a, b):\n    return a + b\n",
                                                 encoding="utf-8")
    assert git(root, "add", "-A").returncode == 0
    assert git(root, "commit", "-m", "init").returncode == 0
    return root


def test_build_openai_provider_reads_key_from_named_env(monkeypatch):
    monkeypatch.setenv("BANDI_TEST_MODEL_KEY", "test-key")
    args = SimpleNamespace(
        provider="openai", api_key_env="BANDI_TEST_MODEL_KEY",
        base_url="https://example.test/v1", model="test-model", timeout=1,
    )
    provider = _build_provider(args)
    assert provider.api_key == "test-key"
    assert provider.base_url == "https://example.test/v1"
    assert provider.model == "test-model"


def test_review_clean_repository(tmp_path):
    root = make_repo(tmp_path)
    report = review_repository(root, run_tests=False)
    assert report.ok is True
    assert report.errors == []
    assert report.changed_files == []


def test_review_flags_bare_except_shell_true_and_secret(tmp_path):
    root = make_repo(tmp_path)
    (root / "v2" / "bandi" / "bad.py").write_text(
        "import subprocess\n"
        "TOKEN = \"sk-" + "a" * 24 + "\"\n"
        "def run():\n"
        "    try:\n"
        "        subprocess.run('echo hi', shell=True)\n"
        "    except:\n"
        "        pass\n",
        encoding="utf-8",
    )
    report = review_repository(root, run_tests=False)
    rules = {item.rule for item in report.errors}
    assert "bare-except" in rules
    assert "shell-true" in rules
    assert "hardcoded-secret" in rules
    assert report.ok is False


def test_review_blocks_direct_m1_outside_entry(tmp_path):
    root = make_repo(tmp_path)
    url = "http://127.0.0.1" + ":" + "18080" + "/runs"
    (root / "v2" / "bandi" / "other.py").write_text(
        f"URL = {url!r}\n", encoding="utf-8")
    report = review_repository(root, run_tests=False)
    assert any(item.rule == "R2_single_m1_entry" for item in report.errors)


def test_worktree_capture_and_remove(tmp_path):
    root = make_repo(tmp_path)
    worktree = create_worktree(root, "sd-test", base_dir=tmp_path / "worktrees")
    try:
        (worktree / "v2" / "bandi" / "feature.py").write_text(
            "def feature():\n    return True\n", encoding="utf-8")
        changes = capture_changes(worktree, output_dir=tmp_path / "out")
        assert changes.changed_files == ["v2/bandi/feature.py"]
        assert Path(changes.patch_path).is_file()
        assert "feature.py" in Path(changes.patch_path).read_text(encoding="utf-8")
        assert "feature.py" in changes.diff_stat
    finally:
        remove_worktree(root, worktree)


def test_worktree_rejects_dirty_main_tree(tmp_path):
    root = make_repo(tmp_path)
    (root / "v2" / "bandi" / "ok.py").write_text("x = 1\n", encoding="utf-8")
    with pytest.raises(WorkspaceError, match="dirty"):
        create_worktree(root, "sd-dirty", base_dir=tmp_path / "worktrees")


class WriteProvider:
    def __init__(self):
        self.turn = 0

    def chat(self, messages, tools=None, **kwargs):
        self.turn += 1
        if self.turn == 1:
            return ProviderResponse(
                content="先写一个最小文件",
                tool_calls=[ToolCall("call-1", "fs.write", {
                    "path": "v2/bandi/new_feature.py",
                    "content": "def new_feature():\n    return 1\n",
                })],
                usage=Usage(10, 5, 1),
            )
        return ProviderResponse(content="已写入并自查", usage=Usage(5, 3, 1))


class FakeM1:
    def __init__(self):
        self.tool_calls = []
        self.finished = None
        self.cancelled = None

    def create_run(self, **kwargs):
        return {"run_id": "run-selfdev"}

    def start_run(self, run_id, key, reserve_micro_usd=None):
        return {"run_id": run_id, "status": "running"}

    def tool_call(self, run_id, tool, args=None, approval_id=None):
        self.tool_calls.append((tool, args))
        return {"decision": "allowed", "attempt_no": len(self.tool_calls)}

    def ack_tool(self, run_id, attempt_no, receipt):
        return {"ok": True}

    def finish_run(self, run_id, key, outcome, charge, attempts):
        self.finished = (run_id, outcome, charge, attempts)
        return {"run_id": run_id, "status": outcome}

    def cancel_run(self, run_id, key, reason="manual_cancel"):
        self.cancelled = (run_id, reason)
        return {"run_id": run_id, "status": "cancelled"}


def test_selfdev_run_writes_only_in_worktree(tmp_path):
    root = make_repo(tmp_path)
    client = FakeM1()
    result = run_selfdev(
        requirement="新增一个 new_feature 函数",
        root=root,
        m1_mode="stub",
        client=client,
        provider=WriteProvider(),
        max_turns=3,
        task_id="sd-agent-test",
        run_tests=False,
        run_dir=tmp_path / "run",
        worktree_base=tmp_path / "worktrees",
        reviewer=lambda worktree, run_tests, timeout: review_repository(
            worktree, run_tests=False, timeout=timeout),
    )
    print("RESULT_DEBUG", result); assert result["status"] == "succeeded"
    assert result["changed_files"] == ["v2/bandi/new_feature.py"]
    assert Path(result["patch_path"]).is_file()
    assert (root / "v2" / "bandi" / "new_feature.py").exists() is False
    assert client.finished[1] == "succeeded"
    assert any(tool == "fs.write" for tool, _ in client.tool_calls)


class FailingCreateM1:
    def create_run(self, **kwargs):
        raise RuntimeError("m1 unavailable")


def test_selfdev_cleans_worktree_when_run_creation_fails(tmp_path):
    root = make_repo(tmp_path)
    base = tmp_path / "worktrees"
    with pytest.raises(RuntimeError, match="m1 unavailable"):
        run_selfdev(
            requirement="新增一个 new_feature 函数",
            root=root,
            m1_mode="stub",
            client=FailingCreateM1(),
            provider=WriteProvider(),
            max_turns=1,
            task_id="sd-create-fail",
            run_tests=False,
            run_dir=tmp_path / "run",
            worktree_base=base,
        )
    assert (base / "sd-create-fail").exists() is False


def test_worktree_preserves_lf_with_autocrlf(tmp_path):
    root = make_repo(tmp_path)
    assert git(root, "config", "core.autocrlf", "true").returncode == 0
    worktree = create_worktree(root, "sd-lf", base_dir=tmp_path / "worktrees")
    try:
        data = (worktree / "v2" / "bandi" / "ok.py").read_bytes()
        assert b"\r\n" not in data
    finally:
        remove_worktree(root, worktree)


def test_worktree_hydrates_ignored_tools(tmp_path):
    root = make_repo(tmp_path)
    tool = root / "tools" / "apache-maven-3.9.9" / "bin" / "mvn.cmd"
    tool.parent.mkdir(parents=True)
    tool.write_text("@echo off\n", encoding="utf-8")
    (root / ".gitignore").write_text("tools/apache-maven-3.9.9/\n", encoding="utf-8")
    assert git(root, "add", ".gitignore").returncode == 0
    assert git(root, "commit", "-m", "ignore maven").returncode == 0
    worktree = create_worktree(
        root, "sd-hydrate", base_dir=tmp_path / "worktrees",
        hydrate=("tools/apache-maven-3.9.9",),
    )
    try:
        copied = worktree / "tools" / "apache-maven-3.9.9" / "bin" / "mvn.cmd"
        assert copied.read_text(encoding="utf-8") == "@echo off\n"
    finally:
        remove_worktree(root, worktree)


class NoWriteProvider:
    def chat(self, messages, tools=None, **kwargs):
        return ProviderResponse(content="已经改好了", usage=Usage(5, 3, 1))


class TextThenWriteProvider:
    def __init__(self):
        self.turn = 0

    def chat(self, messages, tools=None, **kwargs):
        self.turn += 1
        if self.turn == 1:
            return ProviderResponse(content="我先看一下，代码稍后贴出来", usage=Usage(5, 3, 1))
        if self.turn == 2:
            return ProviderResponse(
                content="现在写入",
                tool_calls=[ToolCall("call-2", "fs.write", {
                    "path": "v2/bandi/retry_feature.py",
                    "content": "def retry_feature():\n    return 1\n",
                })],
                usage=Usage(5, 3, 1),
            )
        return ProviderResponse(content="已写入并自查", usage=Usage(5, 3, 1))


def test_selfdev_retries_once_when_model_only_returns_text(tmp_path):
    root = make_repo(tmp_path)
    client = FakeM1()
    provider = TextThenWriteProvider()
    result = run_selfdev(
        requirement="新增一个 retry_feature 函数",
        root=root,
        m1_mode="stub",
        client=client,
        provider=provider, max_turns=2, task_id="sd-retry-no-write",
        run_tests=False,
        run_dir=tmp_path / "run",
        worktree_base=tmp_path / "worktrees",
        reviewer=lambda worktree, run_tests, timeout: review_repository(
            worktree, run_tests=False, timeout=timeout),
    )
    assert provider.turn == 3
    assert result["status"] == "succeeded"
    assert result["changed_files"] == ["v2/bandi/retry_feature.py"]
    assert result["usage"]["prompt_tokens"] == 15
    assert any(tool == "fs.write" for tool, _ in client.tool_calls)


class MaxTurnsProvider:
    def __init__(self):
        self.turn = 0

    def chat(self, messages, tools=None, **kwargs):
        self.turn += 1
        return ProviderResponse(
            content="继续写",
            tool_calls=[ToolCall(f"call-{self.turn}", "fs.write", {
                "path": "v2/bandi/max_turns_feature.py",
                "content": "def max_turns_feature():\n    return 1\n",
            })],
            usage=Usage(5, 3, 1),
        )


def test_selfdev_keeps_patch_when_max_turns_reached(tmp_path):
    root = make_repo(tmp_path)
    client = FakeM1()
    result = run_selfdev(
        requirement="新增一个 max_turns_feature 函数",
        root=root,
        m1_mode="stub",
        client=client,
        provider=MaxTurnsProvider(),
        max_turns=2,
        task_id="sd-max-turns",
        run_tests=False,
        run_dir=tmp_path / "run",
        worktree_base=tmp_path / "worktrees",
        reviewer=lambda worktree, run_tests, timeout: review_repository(
            worktree, run_tests=False, timeout=timeout),
    )
    assert result["status"] == "degraded"
    assert result["changed_files"] == ["v2/bandi/max_turns_feature.py"]
    assert "max turns reached" in result["error"]
    assert Path(result["patch_path"]).is_file()


def test_selfdev_with_no_changes_is_degraded(tmp_path):
    root = make_repo(tmp_path)
    client = FakeM1()
    result = run_selfdev(
        requirement="新增一个函数",
        root=root,
        m1_mode="stub",
        client=client,
        provider=NoWriteProvider(),
        max_turns=1,
        task_id="sd-no-change",
        run_tests=False,
        run_dir=tmp_path / "run",
        worktree_base=tmp_path / "worktrees",
    )
    assert result["status"] == "degraded"
    assert result["changed_files"] == []
    assert "no file changes" in result["error"]
    assert client.finished[1] == "degraded"


class FinishFailM1(FakeM1):
    def finish_run(self, run_id, key, outcome, charge, attempts):
        raise RuntimeError("finish unavailable")


def test_selfdev_marks_degraded_when_m1_finish_fails(tmp_path):
    root = make_repo(tmp_path)
    result = run_selfdev(
        requirement="新增一个 new_feature 函数",
        root=root,
        m1_mode="stub",
        client=FinishFailM1(),
        provider=WriteProvider(),
        max_turns=3,
        task_id="sd-finish-fail",
        run_tests=False,
        run_dir=tmp_path / "run",
        worktree_base=tmp_path / "worktrees",
        reviewer=lambda worktree, run_tests, timeout: review_repository(
            worktree, run_tests=False, timeout=timeout),
    )
    assert result["status"] == "degraded"
    assert "m1 finish failed" in result["error"]


def test_selfdev_prompt_documents_shell_contract():
    from bandi.selfdev.agent import SELFDEV_SYSTEM_PROMPT

    assert "shell.test 的工作目录" in SELFDEV_SYSTEM_PROMPT
    assert "禁止使用 cd" in SELFDEV_SYSTEM_PROMPT
    assert "测试通过后立即停止调用工具" in SELFDEV_SYSTEM_PROMPT
    assert "metadata.next_offset" in SELFDEV_SYSTEM_PROMPT
    assert "不得再运行同一文件" in SELFDEV_SYSTEM_PROMPT


class BlockingProvider:
    def __init__(self):
        self.started = threading.Event()

    def chat(self, messages, tools=None, **kwargs):
        self.started.set()
        time.sleep(0.5)
        return ProviderResponse(content="不应继续执行", usage=Usage(2, 1, 1))


def test_selfdev_cancel_event_skips_review_and_finish(tmp_path):
    root = make_repo(tmp_path)
    client = FakeM1()
    provider = BlockingProvider()
    cancel = threading.Event()
    box: dict[str, object] = {}

    def run() -> None:
        box["result"] = run_selfdev(
            requirement="读取 README 后汇报",
            root=root,
            m1_mode="stub",
            client=client,
            provider=provider,
            max_turns=2,
            task_id="sd-cancel",
            run_tests=False,
            run_dir=tmp_path / "run",
            worktree_base=tmp_path / "worktrees",
            cancel_event=cancel,
        )

    thread = threading.Thread(target=run)
    thread.start()
    assert provider.started.wait(10)
    cancel.set()
    thread.join(30)
    assert thread.is_alive() is False
    result = box["result"]
    assert result["status"] == "cancelled"
    assert result["agent"]["reason_kind"] == "cancelled"
    assert result["error"] == "cancelled"
    assert client.tool_calls == []
    assert client.finished is None
    assert (tmp_path / "run" / "result.json").is_file()

