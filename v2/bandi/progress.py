"""项目进度快照：把仓库状态、测试证据和里程碑汇总给本地控制台。"""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from . import config

# 这里的百分比是“按已列检查点估算”的代码级成熟度，不代表生产验收通过。
MILESTONES: tuple[dict[str, Any], ...] = (
    {
        "id": "M0", "title": "范围与契约冻结", "status": "done", "percent": 100,
        "summary": "契约 v0.5.1、12 条合法转移、24 个冻结文件",
        "code": "vendor/m1-contract",
    },
    {
        "id": "M1", "title": "M1 控制面", "status": "done", "percent": 100,
        "summary": "运行生命周期、预算、审批、取消、Bearer 鉴权",
        "code": "m1/src/main/java/com/bandi/m1",
    },
    {
        "id": "M2", "title": "V2 Worker 与工具", "status": "done", "percent": 100,
        "summary": "AgentLoop、工具执行器、模型 provider、自开发闭环",
        "code": "v2/bandi/worker · v2/bandi/selfdev",
    },
    {
        "id": "M3", "title": "本地联调与恢复", "status": "active", "percent": 92,
        "summary": "任务/审批/取消/重试/强杀恢复已完成；真实飞书 UAT 待做",
        "code": "v2/bandi/local_web.py · v2/bandi/feishu",
    },
    {
        "id": "M4", "title": "安全、运维与部署", "status": "active", "percent": 88,
        "summary": "token、Origin、备份、自启动脚本；目标机服务化待做",
        "code": "m1/src/main/java/com/bandi/m1/http · tools",
    },
    {
        "id": "M5", "title": "验收与发布", "status": "pending", "percent": 62,
        "summary": "RC.4 候选包已生成；真实 UAT、部署签字和 v1.0.0 tag 未完成",
        "code": "var/releases · docs/10",
    },
)

MODULES: tuple[dict[str, Any], ...] = (
    {
        "name": "M1 控制面", "percent": 96, "state": "ready",
        "detail": "契约、预算、审批、取消、Bearer token",
        "code": "m1/src/main/java/com/bandi/m1",
    },
    {
        "name": "V2 编排与工具", "percent": 94, "state": "ready",
        "detail": "AgentLoop、工具执行器、自开发、模型接入",
        "code": "v2/bandi/worker · v2/bandi/selfdev",
    },
    {
        "name": "本地 Web 控制台", "percent": 92, "state": "ready",
        "detail": "任务、审批、取消、重试、Origin 防护",
        "code": "v2/bandi/local_web.py · v2/bandi/web",
    },
    {
        "name": "飞书接入", "percent": 60, "state": "blocked",
        "detail": "代码链已通；真实租户 UAT 与卡片回调未签",
        "code": "v2/bandi/feishu",
    },
    {
        "name": "安全与运维", "percent": 85, "state": "partial",
        "detail": "token、备份、自启动脚本；目标机部署待做",
        "code": "tools · docs/06",
    },
    {
        "name": "交付与发布", "percent": 76, "state": "partial",
        "detail": "RC.4 候选包；production_release=false",
        "code": "var/releases · docs/10",
    },
)

BLOCKERS: tuple[str, ...] = (
    "真实飞书 UAT U1–U7 未签字",
    "card.action.trigger 真实回调未验证",
    "目标 Windows 服务化、部署与备份计划任务未完成",
    "正式 v1.0.0 tag 未打，production_release=false",
)

NEXT_STEPS: tuple[str, ...] = (
    "在真实飞书测试租户跑 U1–U7 与审批回调",
    "把 M1/Web 注册为目标机服务并验证注销重启",
    "完成部署冒烟、备份恢复与回滚演练",
    "真实 UAT 签字后再打 v1.0.0 tag",
)

_PROGRESS_CACHE: tuple[float, dict[str, Any]] | None = None
_PROGRESS_CACHE_LOCK = threading.Lock()
_PROGRESS_CACHE_TTL = 5.0


def _git(*args: str, timeout: float = 5.0) -> str:
    try:
        result = subprocess.run(
            ["git", *args], cwd=config.ROOT, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.rstrip("\r\n") if result.returncode == 0 else ""


def _read_git_head() -> tuple[str, str]:
    """Read HEAD/branch from disk first; git subprocesses can be slow on big worktrees."""
    git_dir = config.ROOT / ".git"
    if git_dir.is_file():
        try:
            text = git_dir.read_text(encoding="utf-8").strip()
            if text.startswith("gitdir:"):
                git_dir = (config.ROOT / text.split(":", 1)[1].strip()).resolve()
        except OSError:
            pass
    try:
        head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
    except OSError:
        return "", ""
    if head.startswith("ref: "):
        ref = head[5:].strip()
        branch = ref.removeprefix("refs/heads/")
        for candidate in (git_dir / ref, config.ROOT / ".git" / ref):
            try:
                value = candidate.read_text(encoding="utf-8").strip()
                if value:
                    return value[:7], branch
            except OSError:
                continue
        return _git("rev-parse", "--short", "HEAD", timeout=1.0), branch
    return head[:7], "HEAD"


def _git_state() -> dict[str, Any]:
    # Keep this endpoint responsive: HEAD/branch come from .git files, while
    # status/log are best-effort with a short deadline.
    head, branch = _read_git_head()
    status = _git("status", "--porcelain", timeout=1.0)
    dirty_files: list[str] = []
    for line in status.splitlines():
        if len(line) > 3:
            dirty_files.append(line[3:])
    commits: list[dict[str, str]] = []
    log = _git("log", "-5", "--pretty=format:%h%x09%cs%x09%s", timeout=1.0)
    for line in log.splitlines():
        parts = line.split("\t", 2)
        if len(parts) == 3:
            commits.append({"hash": parts[0], "date": parts[1], "subject": parts[2]})
    return {
        "head": head or "unknown",
        "branch": branch or "unknown",
        "dirty": bool(dirty_files),
        "dirty_count": len(dirty_files),
        "dirty_files": dirty_files[:8],
        "commits": commits,
    }


def _latest_json(directory: Path, pattern: str) -> dict[str, Any]:
    try:
        files = sorted(directory.glob(pattern), key=lambda item: item.stat().st_mtime, reverse=True)
    except OSError:
        return {}
    for path in files:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict):
            return payload
    return {}


def _release() -> dict[str, Any]:
    releases = config.VAR / "releases"
    try:
        dirs = [item for item in releases.iterdir() if item.is_dir() and (item / "release.json").exists()]
    except OSError:
        return {}
    for directory in sorted(dirs, key=lambda item: item.stat().st_mtime, reverse=True):
        try:
            payload = json.loads((directory / "release.json").read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict) and payload.get("version"):
            return payload
    return {}


def _java_tests() -> str:
    total = 0
    for path in (config.ROOT / "m1" / "target" / "surefire-reports").glob("TEST-*.xml"):
        try:
            match = re.search(r'tests="(\d+)"', path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        if match:
            total += int(match.group(1))
    return f"{total} tests" if total else "—"


def _gate_checks(gate: dict[str, Any]) -> list[dict[str, Any]]:
    steps = {step.get("name"): step for step in gate.get("steps", []) if isinstance(step, dict)}
    tests = (steps.get("tests", {}).get("detail") or {}).get("summary") or "—"
    m1 = steps.get("m1", {}).get("detail") or {}
    m1_summary = m1.get("summary") or _java_tests()
    verdict = "8/8" if gate.get("verdict") == "pass" else "—"
    return [
        {"label": "Python", "value": tests, "ok": gate.get("verdict") == "pass"},
        {"label": "Java", "value": m1_summary, "ok": gate.get("verdict") == "pass"},
        {"label": "八步门禁", "value": verdict, "ok": gate.get("verdict") == "pass"},
    ]


def _verify_checks() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    verify = _latest_json(config.VAR / "verify", "verify-*.json")
    runtime = verify.get("runtime") or {}
    policy = verify.get("policy") or {}
    checks = [
        {"label": "Runtime", "value": f"{runtime.get('passed', '—')}/{runtime.get('total', '—')}",
         "ok": runtime.get("passed") == runtime.get("total") and runtime.get("total") is not None},
        {"label": "Policy", "value": f"{policy.get('passed', '—')}/{policy.get('total', '—')}",
         "ok": policy.get("passed") == policy.get("total") and policy.get("total") is not None},
    ]
    return checks, verify


def build_progress() -> dict[str, Any]:
    """返回控制台进度面板所需的只读快照（短缓存避免轮询拖慢界面）。"""
    global _PROGRESS_CACHE
    now = time.monotonic()
    with _PROGRESS_CACHE_LOCK:
        if _PROGRESS_CACHE is not None and now - _PROGRESS_CACHE[0] < _PROGRESS_CACHE_TTL:
            return _PROGRESS_CACHE[1]
        snapshot = _build_progress_uncached()
        _PROGRESS_CACHE = (now, snapshot)
        return snapshot


def _build_progress_uncached() -> dict[str, Any]:
    git_state = _git_state()
    gate = _latest_json(config.DELIVERY_DIR, "latest.json")
    release = _release()
    verify_checks, _ = _verify_checks()
    checks = _gate_checks(gate) + verify_checks
    overall = round(sum(item["percent"] for item in MILESTONES) / len(MILESTONES))
    active = next((item for item in reversed(MILESTONES) if item["status"] == "active"), MILESTONES[0])
    return {
        "version": release.get("version") or "未打包",
        "production_release": bool(release.get("production_release", False)),
        "head": git_state["head"],
        "branch": git_state["branch"],
        "dirty": git_state["dirty"],
        "dirty_count": git_state["dirty_count"],
        "dirty_files": git_state["dirty_files"],
        "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "overall": overall,
        "stage": {
            "id": active["id"],
            "title": active["title"],
            "summary": active["summary"],
        },
        "milestones": list(MILESTONES),
        "modules": list(MODULES),
        "checks": checks,
        "commits": git_state["commits"],
        "blockers": list(BLOCKERS),
        "next_steps": list(NEXT_STEPS),
        "gate": {
            "verdict": gate.get("verdict") or "—",
            "head": gate.get("head") or "—",
            "when": gate.get("when") or "—",
        },
    }
