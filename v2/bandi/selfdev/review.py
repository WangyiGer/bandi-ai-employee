"""代码审查器：先做确定性检查，再决定是否跑测试。

它不是“让模型看一眼”，而是可复现的 gate：
- Python 语法编译；
- 裸 except、shell=True、eval/exec、pickle.loads 等高风险写法；
- 硬编码密钥、直接访问 M1 的越界调用；
- git diff 空白错误；
- 可选 pytest / mvn test。

审查结果同时产出 JSON 与 Markdown，供本地 Web、CLI 和自开发流水线复用。
"""

from __future__ import annotations

import ast
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import tokenize
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

SKIP_DIRS = {".git", "var", ".venv", "venv", "node_modules", "__pycache__",
             ".mypy_cache", ".pytest_cache", "target", "tools/apache-maven-3.9.9"}
SOURCE_ROOTS = ("v2/bandi", "v2/tests", "m1/src")

SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"ghp_[A-Za-z0-9]{30,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]
DIRECT_M1 = re.compile(r"https?://(?:127\.0\.0\.1|localhost):18080")
M1_ENTRY_FILES = {"bandi/config.py", "bandi/m1client.py"}
BARE_TODO = re.compile(r"\b(TODO|FIXME|XXX)\b")


@dataclass
class Finding:
    severity: str
    rule: str
    file: str
    line: int
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {"severity": self.severity, "rule": self.rule, "file": self.file,
                "line": self.line, "message": self.message}


@dataclass
class TestResult:
    name: str
    command: str
    returncode: int
    output: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "command": self.command,
                "returncode": self.returncode, "ok": self.ok,
                "output": self.output}


@dataclass
class ReviewReport:
    root: str
    generated_at: str
    findings: list[Finding] = field(default_factory=list)
    tests: list[TestResult] = field(default_factory=list)
    changed_files: list[str] = field(default_factory=list)

    @property
    def errors(self) -> list[Finding]:
        return [item for item in self.findings if item.severity == "error"]

    @property
    def warnings(self) -> list[Finding]:
        return [item for item in self.findings if item.severity == "warn"]

    @property
    def ok(self) -> bool:
        return not self.errors and all(item.ok for item in self.tests)

    @property
    def summary(self) -> str:
        if self.ok:
            tests = "未运行测试" if not self.tests else f"{len(self.tests)} 组测试通过"
            return f"审查通过：{len(self.findings)} 条提示，{tests}"
        return (f"审查未通过：{len(self.errors)} 个 error、{len(self.warnings)} 个 warn，"
                f"{sum(1 for item in self.tests if not item.ok)} 组测试失败")

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "summary": self.summary,
            "root": self.root,
            "generated_at": self.generated_at,
            "changed_files": self.changed_files,
            "findings": [item.to_dict() for item in self.findings],
            "tests": [item.to_dict() for item in self.tests],
            "counts": {
                "error": len(self.errors),
                "warn": len(self.warnings),
                "info": len([item for item in self.findings if item.severity == "info"]),
            },
        }

    def to_markdown(self) -> str:
        lines = ["# 代码审查报告", "",
                 f"- 结论：**{'PASS' if self.ok else 'FAIL'}**",
                 f"- 摘要：{self.summary}",
                 f"- 根目录：`{self.root}`",
                 f"- 生成时间：{self.generated_at}", ""]
        lines.append("## 变更文件")
        lines.append("")
        if self.changed_files:
            lines.extend(f"- `{name}`" for name in self.changed_files)
        else:
            lines.append("- 无")
        lines.extend(["", "## 审查发现", ""])
        if self.findings:
            lines.append("| 级别 | 规则 | 位置 | 说明 |")
            lines.append("|---|---|---|---|")
            for item in self.findings:
                message = item.message.replace("|", "\\|").replace("\n", " ")
                lines.append(f"| {item.severity} | `{item.rule}` | "
                             f"`{item.file}:{item.line}` | {message} |")
        else:
            lines.append("- 无")
        lines.extend(["", "## 测试", ""])
        if self.tests:
            for item in self.tests:
                lines.append(f"### {item.name} · {'PASS' if item.ok else 'FAIL'}")
                lines.append("")
                lines.append(f"```text\n$ {item.command}\n{item.output.strip()}\n```")
                lines.append("")
        else:
            lines.append("- 未运行测试")
        return "\n".join(lines).rstrip() + "\n"


def _relative(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _iter_sources(root: Path) -> Iterable[Path]:
    for base in SOURCE_ROOTS:
        target = root / base
        if not target.exists():
            continue
        for path in sorted(target.rglob("*")):
            if path.suffix not in {".py", ".java"}:
                continue
            if any(part in SKIP_DIRS for part in path.parts):
                continue
            if path.is_file():
                yield path
    # 兼容根目录下直接放 py 的小项目
    for path in sorted(root.glob("*.py")):
        if path.is_file():
            yield path


def _check_python(path: Path, relative: str) -> list[Finding]:
    findings: list[Finding] = []
    try:
        source = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return [Finding("error", "encoding", relative, 1, "文件不是 UTF-8 编码")]
    try:
        tree = ast.parse(source, filename=relative)
    except SyntaxError as exc:
        return [Finding("error", "python-syntax", relative, int(exc.lineno or 1),
                        f"Python 语法错误：{exc.msg}")]

    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and node.type is None:
            findings.append(Finding("error", "bare-except", relative, node.lineno,
                                    "裸 except 会吞掉 KeyboardInterrupt/SystemExit，请捕获具体异常"))
        if isinstance(node, ast.Call):
            name = _call_name(node.func)
            if name in {"eval", "exec"}:
                findings.append(Finding("warn", "dynamic-exec", relative, node.lineno,
                                        f"{name}() 会执行任意代码，审查时需确认输入可信"))
            if name in {"pickle.load", "pickle.loads"}:
                findings.append(Finding("warn", "unsafe-pickle", relative, node.lineno,
                                        "pickle 反序列化不可信数据可导致任意代码执行"))
            if name in {"os.system"}:
                findings.append(Finding("error", "os-system", relative, node.lineno,
                                        "os.system 直接拼接 shell，改用参数列表 + subprocess"))
            if name.startswith("subprocess."):
                for keyword in node.keywords:
                    if keyword.arg == "shell" and isinstance(keyword.value, ast.Constant) \
                            and keyword.value.value is True:
                        findings.append(Finding("error", "shell-true", relative, node.lineno,
                                                "subprocess(..., shell=True) 容易注入，必须移除"))
    for line_no, line in enumerate(source.splitlines(), 1):
        for pattern in SECRET_PATTERNS:
            if pattern.search(line):
                findings.append(Finding("error", "hardcoded-secret", relative, line_no,
                                        "疑似硬编码密钥/私钥，必须移到环境变量"))
                break
        if DIRECT_M1.search(line) and relative not in M1_ENTRY_FILES \
                and not relative.endswith("config.py"):
            findings.append(Finding("error", "R2_single_m1_entry", relative, line_no,
                                    "直接访问 M1 地址；M1 入口应只保留在 m1client/config"))
    findings.extend(_todo_findings(source, relative))
    return findings


def _todo_findings(source: str, relative: str) -> list[Finding]:
    """只扫注释里的 TODO/FIXME，避免把规则说明/测试夹具本身当成待办。"""
    findings: list[Finding] = []
    try:
        tokens = tokenize.generate_tokens(io.StringIO(source).readline)
        for token in tokens:
            if token.type == tokenize.COMMENT and BARE_TODO.search(token.string):
                findings.append(Finding("info", "todo", relative, token.start[0],
                                        "存在 TODO/FIXME 标记"))
    except (tokenize.TokenError, IndentationError):
        pass
    return findings


def _call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        left = _call_name(node.value)
        return f"{left}.{node.attr}" if left else node.attr
    return ""


def _git(root: Path, *args: str, timeout: float = 30) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=timeout)


def _changed_files(root: Path) -> list[str]:
    try:
        status = _git(root, "status", "--porcelain")
    except (OSError, subprocess.SubprocessError):
        return []
    if status.returncode != 0:
        return []
    result: list[str] = []
    for line in status.stdout.splitlines():
        if len(line) < 4:
            continue
        name = line[3:].strip()
        if " -> " in name:
            name = name.split(" -> ", 1)[1]
        if name:
            result.append(name)
    return result


def _run_test(name: str, command: list[str], cwd: Path, timeout: float,
              cancel_event: threading.Event | None = None) -> TestResult:
    if cancel_event is not None and cancel_event.is_set():
        return TestResult(name, " ".join(command), 130, "cancelled")
    started = time.monotonic()
    try:
        proc = subprocess.Popen(
            command, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", shell=False,
            env={**os.environ, "PYTHONPATH": str(cwd)},
        )
    except OSError as exc:
        return TestResult(name, " ".join(command), 127, f"{type(exc).__name__}: {exc}")
    cancelled = False
    timed_out = False
    while proc.poll() is None:
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            proc.terminate()
            break
        if timeout and time.monotonic() - started > timeout:
            timed_out = True
            proc.terminate()
            break
        try:
            proc.wait(timeout=0.2)
        except subprocess.TimeoutExpired:
            continue
    if cancelled or timed_out:
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
    stdout, stderr = proc.communicate()
    output = ((stdout or "") + (stderr or ""))[-12_000:]
    if cancelled:
        return TestResult(name, " ".join(command), 130, "cancelled\n" + output)
    if timed_out:
        return TestResult(name, " ".join(command), 124, f"timeout after {timeout}s\n" + output)
    return TestResult(name, " ".join(command), proc.returncode, output)


def _run_tests(root: Path, timeout: float,
               cancel_event: threading.Event | None = None) -> list[TestResult]:
    results: list[TestResult] = []
    v2 = root / "v2"
    if cancel_event is not None and cancel_event.is_set():
        return [TestResult("cancelled", "", 130, "cancelled before tests")]
    if (v2 / "tests").is_dir():
        results.append(_run_test("pytest", [sys.executable, "-m", "pytest", "-q"],
                                 v2, timeout, cancel_event))
    if cancel_event is not None and cancel_event.is_set():
        results.append(TestResult("cancelled", "", 130, "cancelled between suites"))
        return results
    if (root / "m1" / "pom.xml").is_file():
        mvn_ps1 = root / "tools" / "mvn.ps1"
        if mvn_ps1.is_file():
            command = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                       "-File", str(mvn_ps1), "-f", "m1\\pom.xml", "-B", "test"]
            results.append(_run_test("mvn-test", command, root, timeout, cancel_event))
        else:
            results.append(_run_test("mvn-test", ["mvn", "-f", "m1/pom.xml", "-B", "test"],
                                     root, timeout, cancel_event))
    return results


def review_repository(root: str | Path = ".", *, run_tests: bool = True,
                      timeout: float = 180.0,
                      cancel_event: threading.Event | None = None) -> ReviewReport:
    root_path = Path(root).resolve()
    if not root_path.is_dir():
        raise ValueError(f"root is not a directory: {root_path}")
    findings: list[Finding] = []
    for path in _iter_sources(root_path):
        if cancel_event is not None and cancel_event.is_set():
            findings.append(Finding("info", "cancelled", ".", 1, "审查被用户取消"))
            break
        relative = _relative(path, root_path)
        if path.suffix == ".py":
            findings.extend(_check_python(path, relative))
        else:
            findings.extend(_check_java(path, relative))
    if cancel_event is not None and cancel_event.is_set():
        return ReviewReport(root=str(root_path),
                            generated_at=datetime.now().astimezone().isoformat(timespec="seconds"),
                            findings=findings, tests=[],
                            changed_files=_changed_files(root_path))
    try:
        diff_check = _git(root_path, "diff", "--check")
        cached_check = _git(root_path, "diff", "--cached", "--check")
        for label, result in (("working-tree", diff_check), ("staged", cached_check)):
            if result.returncode != 0:
                output = (result.stdout or "") + (result.stderr or "")
                findings.append(Finding("error", "git-diff-check", ".", 1,
                                        f"git diff --check ({label}) 失败：{output.strip()[:1200]}"))
    except (OSError, subprocess.SubprocessError):
        pass
    tests = _run_tests(root_path, timeout, cancel_event) if run_tests else []
    return ReviewReport(root=str(root_path),
                        generated_at=datetime.now().astimezone().isoformat(timespec="seconds"),
                        findings=findings, tests=tests,
                        changed_files=_changed_files(root_path))


def _check_java(path: Path, relative: str) -> list[Finding]:
    """Java 只做低成本文本规则；编译与测试交给 mvn。"""
    findings: list[Finding] = []
    try:
        source = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return [Finding("error", "encoding", relative, 1, "文件不是 UTF-8 编码")]
    for line_no, line in enumerate(source.splitlines(), 1):
        if re.search(r"System\.exit\(", line) and "main(" not in line:
            findings.append(Finding("info", "java-system-exit", relative, line_no,
                                    "非 main 代码调用 System.exit，测试与服务化时需注意"))
        for pattern in SECRET_PATTERNS:
            if pattern.search(line):
                findings.append(Finding("error", "hardcoded-secret", relative, line_no,
                                        "疑似硬编码密钥/私钥，必须移到环境变量"))
                break
    return findings


def write_report(report: ReviewReport, output_dir: str | Path) -> dict[str, str]:
    target = Path(output_dir)
    target.mkdir(parents=True, exist_ok=True)
    json_path = target / "review.json"
    md_path = target / "review.md"
    json_path.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n",
                         encoding="utf-8")
    md_path.write_text(report.to_markdown(), encoding="utf-8")
    return {"json": str(json_path), "markdown": str(md_path)}
