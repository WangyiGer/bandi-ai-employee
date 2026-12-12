"""八步交付门禁：每步重新读真实状态，失败即停，--resume 从失败步续跑。

退出码：0 全过 / 2 代码判红 / 1 环境错误（缺 git、pytest、mvn 等）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
V2 = ROOT / "v2"
DELIVERY_DIR = ROOT / "var" / "delivery"
CST = timezone(timedelta(hours=8))

SECRET_PATTERNS = [
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN (?:RSA|OPENSSH|EC|DSA) PRIVATE KEY-----"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"ghp_[A-Za-z0-9]{36}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"(?i)(password|passwd|secret|api_key|apikey|access_token)\s*[:=]\s*[\"'][^\"']{8,}[\"']"),
]

SCAN_EXEMPT_PARTS = {".git", "var", "vendor", "node_modules", "__pycache__", ".pytest_cache",
                     "target", "tests", "fixtures", ".handoff"}
BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".zip", ".jar", ".db",
                   ".pyc", ".pdf", ".woff", ".woff2", ".ttf"}


class GateEnvironmentError(RuntimeError):
    pass


@dataclass
class StepResult:
    no: int
    name: str
    result: str
    detail: dict[str, Any] = field(default_factory=dict)
    cost_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {"no": self.no, "name": self.name, "result": self.result, "detail": self.detail}


@dataclass
class Boundary:
    allow: list[str] = field(default_factory=list)
    deny: list[str] = field(default_factory=list)
    exempt: list[str] = field(default_factory=list)


def parse_task_card(path: Path) -> Boundary:
    boundary = Boundary()
    if not path.exists():
        return boundary
    section = None
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        stripped = raw.strip()
        is_heading = stripped.startswith("#")
        line = stripped.lstrip("#").strip() if is_heading else stripped
        upper = line.upper()
        if upper in ("ALLOW:", "DENY:", "EXEMPT:"):
            section = upper[:-1].lower()
            continue
        if is_heading:
            section = None
            continue
        if not line:
            continue
        if section and line.startswith("-"):
            item = line[1:].strip()
            if item:
                getattr(boundary, section).append(item)
    return boundary


def _run(cmd: list[str], cwd: Path, timeout: float = 900, env: dict | None = None,
         stdout_path: Path | None = None) -> subprocess.CompletedProcess:
    merged = dict(os.environ)
    if env:
        merged.update(env)
    if stdout_path is not None:
        stdout_path.parent.mkdir(parents=True, exist_ok=True)
        with stdout_path.open("w", encoding="utf-8", errors="replace") as stream:
            return subprocess.run(
                cmd, cwd=str(cwd), stdout=stream, stderr=subprocess.STDOUT,
                timeout=timeout, env=merged,
            )
    return subprocess.run(
        cmd, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=timeout, env=merged,
    )


def git_head(root: Path) -> str:
    try:
        completed = _run(["git", "rev-parse", "--short=12", "HEAD"], root, timeout=30)
    except (FileNotFoundError, OSError) as exc:
        raise GateEnvironmentError(f"git not available: {exc}") from exc
    if completed.returncode != 0:
        raise GateEnvironmentError("git HEAD not found: " + (completed.stderr or "").strip()[:300])
    return completed.stdout.strip()


def git_changed_files(root: Path) -> list[str]:
    try:
        completed = _run(["git", "status", "--porcelain=v1"], root, timeout=30)
    except (FileNotFoundError, OSError) as exc:
        raise GateEnvironmentError(f"git not available: {exc}") from exc
    if completed.returncode != 0:
        raise GateEnvironmentError("git status failed: " + (completed.stderr or "").strip()[:300])
    files: list[str] = []
    for line in completed.stdout.splitlines():
        if len(line) < 4:
            continue
        path = line[3:].strip()
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        path = path.strip('"')
        if path and path not in files:
            files.append(path)
    return files


def git_tracked_files(root: Path) -> list[str]:
    completed = _run(["git", "ls-files"], root, timeout=30)
    if completed.returncode != 0:
        return []
    return [line.strip() for line in completed.stdout.splitlines() if line.strip()]


def _matches(path: str, prefixes: list[str]) -> bool:
    return any(path == prefix or path.startswith(prefix) for prefix in prefixes)


def scope_step(root: Path, boundary: Boundary, changed: list[str]) -> StepResult:
    violations = []
    exempted = []
    for path in changed:
        if _matches(path, boundary.exempt):
            exempted.append(path)
            continue
        if boundary.deny and _matches(path, boundary.deny):
            violations.append(path)
            continue
        if boundary.allow and not _matches(path, boundary.allow):
            violations.append(path)
    detail = {"changed": len(changed), "files": changed[:50],
              "exempt": exempted, "violations": violations,
              "boundary": {"allow": boundary.allow, "deny": boundary.deny, "exempt": boundary.exempt}}
    return StepResult(1, "scope", "fail" if violations else "pass", detail)


def contract_step(root: Path) -> StepResult:
    sys.path.insert(0, str(V2))
    from bandi.contract import verify_freeze  # noqa: PLC0415

    drift = verify_freeze(root / "vendor" / "m1-contract")
    return StepResult(2, "contract", "fail" if drift else "pass", {"drift": drift})


def scan_secrets_in_text(text: str) -> list[int]:
    hits: list[int] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if any(pattern.search(line) for pattern in SECRET_PATTERNS):
            hits.append(number)
    return hits


def _scannable_files(root: Path, changed: list[str]) -> list[Path]:
    candidates = changed or git_tracked_files(root)
    result = []
    for relative in candidates:
        path = root / relative
        if not path.is_file():
            continue
        parts = set(Path(relative).parts)
        if parts & SCAN_EXEMPT_PARTS:
            continue
        if path.suffix.lower() in BINARY_SUFFIXES:
            continue
        result.append(path)
    return result


def secrets_step(root: Path, changed: list[str]) -> StepResult:
    hits = []
    for path in _scannable_files(root, changed):
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (UnicodeDecodeError, OSError):
            continue
        relative = path.relative_to(root).as_posix()
        for line in scan_secrets_in_text(text):
            hits.append(f"{relative}:{line}")
    return StepResult(3, "secrets", "fail" if hits else "pass", {"hits": hits})


def tests_step(root: Path) -> StepResult:
    log = DELIVERY_DIR / "pytest.log"
    try:
        completed = _run([sys.executable, "-m", "pytest", "-q"], root / "v2", timeout=1200,
                         env={"PYTHONPATH": str(root / "v2"), "PYTHONIOENCODING": "utf-8"},
                         stdout_path=log)
    except FileNotFoundError as exc:
        raise GateEnvironmentError(f"pytest unavailable: {exc}") from exc
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines() if log.is_file() else []
    tail = [line for line in lines if line.strip()]
    detail = {"cmd": "pytest -q", "exit_code": completed.returncode,
              "summary": tail[-1] if tail else "", "log": str(log)}
    return StepResult(4, "tests", "pass" if completed.returncode == 0 else "fail", detail)


def _find_mvn(root: Path) -> str | None:
    if os.environ.get("BANDI_MVN"):
        return os.environ["BANDI_MVN"]
    local = root / "tools" / "apache-maven-3.9.9" / "bin" / "mvn.cmd"
    if local.exists():
        return str(local)
    return shutil.which("mvn")


def _java_home() -> str | None:
    if os.environ.get("JAVA_HOME"):
        return os.environ["JAVA_HOME"]
    javac = shutil.which("javac")
    if not javac:
        return None
    return str(Path(javac).resolve().parent.parent)


def m1_step(root: Path) -> StepResult:
    mvn = _find_mvn(root)
    if not mvn:
        raise GateEnvironmentError("mvn not found; install Maven or set BANDI_MVN")
    java_home = _java_home()
    command = [mvn, "-B", "-q", "test"]
    if mvn.lower().endswith((".cmd", ".bat")):
        command = ["cmd", "/c", *command]
    env = {"PYTHONIOENCODING": "utf-8"}
    if java_home:
        env["JAVA_HOME"] = java_home
    completed = _run(command, root / "m1", timeout=1200, env=env)
    tail = [line for line in (completed.stdout or "").splitlines() if line.strip()]
    detail = {"cmd": "mvn -B -q test", "exit_code": completed.returncode,
              "summary": tail[-1] if tail else ""}
    return StepResult(5, "m1", "pass" if completed.returncode == 0 else "fail", detail)


def docs_step(root: Path, strict: bool) -> StepResult:
    required = [root / "README.md", root / "docs" / "01-项目分析与还原说明.md"]
    missing = [str(path.relative_to(root)) for path in required if not path.exists()]
    results = sorted((root / ".handoff").glob("RESULT-*.md")) if (root / ".handoff").exists() else []
    if strict and not results:
        missing.append(".handoff/RESULT-*.md")
    return StepResult(6, "docs", "fail" if missing else "pass",
                      {"missing": missing, "strict_docs": strict,
                       "results": [path.name for path in results]})


def rollback_step(root: Path) -> StepResult:
    head = git_head(root)
    doc = root / "docs" / "ROLLBACK.md"
    if not doc.exists():
        return StepResult(7, "rollback", "fail", {"missing": "docs/ROLLBACK.md"})
    return StepResult(7, "rollback", "pass",
                      {"rollback_cmd": f"git revert --no-edit {head}", "head": head})


def _write_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                   encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def _read_latest() -> dict | None:
    path = DELIVERY_DIR / "latest.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def run_gate(task_path: Path, *, strict_docs: bool = False, resume: bool = False) -> tuple[dict, int]:
    DELIVERY_DIR.mkdir(parents=True, exist_ok=True)
    started = time.time()
    try:
        head = git_head(ROOT)
    except GateEnvironmentError as exc:
        payload = {
            "head": None, "verdict": "error", "exit_code": 1,
            "failed_step": "git", "error": str(exc),
            "when": datetime.now(CST).isoformat(timespec="seconds"),
            "ms": int((time.time() - started) * 1000),
        }
        _write_atomic(DELIVERY_DIR / "latest.json", payload)
        return payload, 1

    boundary = parse_task_card(task_path)
    changed = git_changed_files(ROOT)
    previous = _read_latest() if resume else None
    skip_passed = bool(previous and previous.get("head") == head
                       and previous.get("verdict") in ("pass", "fail"))

    steps: list[StepResult] = []
    timing: dict[str, int] = {}
    exit_code = 0
    failed_step = None

    actions = [
        (1, "scope", lambda: scope_step(ROOT, boundary, changed)),
        (2, "contract", lambda: contract_step(ROOT)),
        (3, "secrets", lambda: secrets_step(ROOT, changed)),
        (4, "tests", lambda: tests_step(ROOT)),
        (5, "m1", lambda: m1_step(ROOT)),
        (6, "docs", lambda: docs_step(ROOT, strict_docs)),
        (7, "rollback", lambda: rollback_step(ROOT)),
    ]

    for number, name, action in actions:
        if skip_passed and failed_step is None:
            prior = next((item for item in previous.get("steps", [])
                          if item.get("name") == name and item.get("result") == "pass"), None)
            if prior is not None:
                step = StepResult(number, name, "pass", {"resumed": True, **prior.get("detail", {})})
                steps.append(step)
                continue
        step_started = time.time()
        try:
            step = action()
        except GateEnvironmentError as exc:
            step = StepResult(number, name, "error", {"error": str(exc)})
        except Exception as exc:  # noqa: BLE001 - 门禁自身异常归环境错误
            step = StepResult(number, name, "error", {"error": f"{type(exc).__name__}: {exc}"})
        timing[name] = int((time.time() - step_started) * 1000)
        steps.append(step)
        if step.result in ("fail", "error"):
            failed_step = name
            exit_code = 1 if step.result == "error" else 2
            break

    rollback_cmd = None
    if any(step.name == "rollback" and step.result == "pass" for step in steps):
        rollback_cmd = next(step.detail.get("rollback_cmd") for step in steps
                            if step.name == "rollback")
    elif exit_code == 0:
        rollback_cmd = f"git revert --no-edit {head}"

    verdict = "pass" if exit_code == 0 else ("error" if exit_code == 1 else "fail")
    if exit_code == 0:
        steps.append(StepResult(8, "verdict", "pass", {"rollback_cmd": rollback_cmd}))
    payload = {
        "head": head,
        "verdict": verdict,
        "exit_code": exit_code,
        "failed_step": failed_step,
        "steps": [step.to_dict() for step in steps],
        "rollback_cmd": rollback_cmd,
        "task_card": str(task_path),
        "when": datetime.now(CST).isoformat(timespec="seconds"),
        "ms": int((time.time() - started) * 1000),
        "timing": timing,
    }
    _write_atomic(DELIVERY_DIR / f"{head}.json", payload)
    _write_atomic(DELIVERY_DIR / "latest.json", payload)
    return payload, exit_code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="小臭屋八步交付门禁")
    parser.add_argument("--task", required=True, help="TASK 卡路径（读取 _Boundary_）")
    parser.add_argument("--strict-docs", action="store_true", help="严格文档模式：缺 RESULT 回执即判红")
    parser.add_argument("--resume", action="store_true", help="从上次失败步续跑")
    args = parser.parse_args(argv)
    payload, code = run_gate(Path(args.task), strict_docs=args.strict_docs, resume=args.resume)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
