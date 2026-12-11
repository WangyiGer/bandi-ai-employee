"""受控工具执行器：所有文件/命令/HTTP 操作都要过 boundary 与硬限制。

M1 仍是 PEP 权威；本执行器只负责“已经放行之后真正动手”，并返回可审计的回执。
"""

from __future__ import annotations

import ipaddress
import os
import shlex
import shutil
import socket
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DANGEROUS = {"fs.delete", "shell.exec", "mail.send", "db.drop"}
DEFAULT_COMMANDS = {"python", "python.exe", "python3", "mvn", "mvn.cmd", "git", "pytest"}


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Return None so urllib surfaces the 3xx instead of following it."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None



TOOL_SCHEMAS: list[dict[str, Any]] = [
    {"type": "function", "function": {"name": "fs.read", "description": "读取文本文件；支持 offset/limit 分页，单次最多 2000 字节",
     "parameters": {"type": "object", "properties": {
         "path": {"type": "string"},
         "offset": {"type": "integer", "minimum": 0, "description": "字节偏移，默认 0"},
         "limit": {"type": "integer", "minimum": 1, "maximum": 2000,
                   "description": "本次最多读取字节数，默认 2000"}},
                    "required": ["path"]}}},
    {"type": "function", "function": {"name": "fs.list", "description": "列出目录",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}},
    {"type": "function", "function": {"name": "fs.write", "description": "写入文本文件",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"},
                                                     "content": {"type": "string"}},
                    "required": ["path", "content"]}}},
    {"type": "function", "function": {"name": "fs.delete", "description": "删除文件/空目录（需审批）",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}},
                    "required": ["path"]}}},
    {"type": "function", "function": {"name": "shell.test", "description": "运行受控测试命令",
     "parameters": {"type": "object", "properties": {"command": {"type": "string"}},
                    "required": ["command"]}}},
    {"type": "function", "function": {"name": "shell.exec", "description": "运行受控命令（需审批）",
     "parameters": {"type": "object", "properties": {"command": {"type": "string"}},
                    "required": ["command"]}}},
    {"type": "function", "function": {"name": "http.get", "description": "GET 白名单 URL",
     "parameters": {"type": "object", "properties": {"url": {"type": "string"}},
                    "required": ["url"]}}},
    {"type": "function", "function": {"name": "git.status", "description": "查看 git 状态",
     "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {"name": "mail.send", "description": "发送邮件（需审批，v1 stub）",
     "parameters": {"type": "object", "properties": {"to": {"type": "string"},
                                                     "subject": {"type": "string"},
                                                     "body": {"type": "string"}}}}},
    {"type": "function", "function": {"name": "db.drop", "description": "删除数据库（需审批，v1 stub）",
     "parameters": {"type": "object", "properties": {"name": {"type": "string"}}}}},
]


@dataclass
class ToolResult:
    tool: str
    ok: bool
    output: str = ""
    error: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"tool": self.tool, "ok": self.ok, "output": self.output,
                "error": self.error, "metadata": self.metadata}


class ToolExecutor:
    def __init__(self, root: str | Path, *, allow: list[str] | None = None,
                 deny: list[str] | None = None, http_allow: list[str] | None = None,
                 command_allow: set[str] | None = None, timeout: float = 30.0,
                 max_output: int = 100_000, allow_unsafe_tests: bool = False):
        self.root = Path(root).resolve()
        self.allow = [self._normalize_prefix(item) for item in (allow or []) if item]
        self.deny = [self._normalize_prefix(item) for item in (deny or []) if item]
        self.http_allow = {item.lower() for item in (http_allow or []) if item}
        self.command_allow = command_allow or DEFAULT_COMMANDS
        self.timeout = timeout
        self.max_output = max_output
        self.allow_unsafe_tests = (
            allow_unsafe_tests
            or os.environ.get("BANDI_ALLOW_UNSANDBOXED_TESTS") == "1"
        )

    @staticmethod
    def _normalize_prefix(value: str) -> str:
        return value.replace("\\", "/").strip("/")

    def _safe_path(self, value: str) -> Path:
        if not value or "\x00" in value:
            raise ValueError("path is empty or contains NUL")
        candidate = (self.root / value).resolve()
        try:
            relative = candidate.relative_to(self.root).as_posix()
        except ValueError as exc:
            raise ValueError("path escapes workspace root") from exc
        if self.allow and "." not in self.allow and not any(relative == p or relative.startswith(p + "/") for p in self.allow):
            raise ValueError(f"path outside allow boundary: {relative}")
        if any(relative == p or relative.startswith(p + "/") for p in self.deny):
            raise ValueError(f"path is denied: {relative}")
        return candidate

    def _check_approval(self, tool: str, approval_id: str | None) -> None:
        if tool in DANGEROUS and not approval_id:
            raise PermissionError(f"{tool} requires approval_id")

    def execute(self, tool: str, args: dict[str, Any] | None = None,
                approval_id: str | None = None) -> ToolResult:
        args = args or {}
        try:
            if tool == "shell.test" and not self.allow_unsafe_tests:
                return ToolResult(tool, False,
                                  error="shell.test is disabled: a worktree is not a process sandbox; "
                                        "set BANDI_ALLOW_UNSANDBOXED_TESTS=1 only on a trusted host")
            self._check_approval(tool, approval_id)
            handler = getattr(self, f"_tool_{tool.replace('.', '_')}", None)
            if handler is None:
                return ToolResult(tool, False, error=f"unknown tool: {tool}")
            return handler(args, approval_id)
        except PermissionError as exc:
            return ToolResult(tool, False, error=str(exc), metadata={"approval_required": True})
        except Exception as exc:  # noqa: BLE001 - 工具错误必须变成回执，不拖垮 agent
            return ToolResult(tool, False, error=f"{type(exc).__name__}: {exc}")

    # ---------- fs ----------

    def _tool_fs_read(self, args: dict[str, Any], _approval_id: str | None) -> ToolResult:
        path = self._safe_path(str(args.get("path") or ""))
        if not path.is_file():
            return ToolResult("fs.read", False, error="not a file")
        total = path.stat().st_size
        offset = max(0, int(args.get("offset") or 0))
        limit = int(args.get("limit") or 2000)
        limit = max(1, min(limit, 2000, self.max_output))
        if offset > total:
            return ToolResult("fs.read", False, error="offset beyond file size",
                              metadata={"total_bytes": total, "offset": offset})
        with path.open("rb") as handle:
            handle.seek(offset)
            chunk = handle.read(limit)
        text = chunk.decode("utf-8", "replace")
        metadata: dict[str, Any] = {"bytes": len(chunk), "total_bytes": total,
                                    "offset": offset}
        next_offset = offset + len(chunk)
        if next_offset < total:
            metadata["truncated"] = True
            metadata["next_offset"] = next_offset
        return ToolResult("fs.read", True, output=text, metadata=metadata)

    def _tool_fs_list(self, args: dict[str, Any], _approval_id: str | None) -> ToolResult:
        path = self._safe_path(str(args.get("path") or "."))
        if not path.is_dir():
            return ToolResult("fs.list", False, error="not a directory")
        names = sorted(item.name + ("/" if item.is_dir() else "") for item in path.iterdir())
        return ToolResult("fs.list", True, output="\n".join(names[:2000]))

    def _tool_fs_write(self, args: dict[str, Any], _approval_id: str | None) -> ToolResult:
        path = self._safe_path(str(args.get("path") or ""))
        content = str(args.get("content") or "")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
        return ToolResult("fs.write", True, output=f"wrote {len(content)} chars",
                          metadata={"bytes": len(content.encode('utf-8'))})

    def _tool_fs_delete(self, args: dict[str, Any], _approval_id: str | None) -> ToolResult:
        path = self._safe_path(str(args.get("path") or ""))
        if path.is_dir():
            if any(path.iterdir()):
                return ToolResult("fs.delete", False, error="directory is not empty")
            path.rmdir()
        elif path.exists():
            path.unlink()
        else:
            return ToolResult("fs.delete", False, error="path does not exist")
        return ToolResult("fs.delete", True, output="deleted")

    # ---------- shell ----------

    def _validate_test_command(self, parts: list[str]) -> None:
        """Keep shell.test to test-shaped commands.

        shell.exec remains the explicitly approved arbitrary-command path. A
        worktree only isolates files; allowing `python -c` or `git clean` here
        would quietly restore full host access to a write-capable agent.
        """
        executable = Path(parts[0]).name.lower()
        rest = parts[1:]
        if executable in {"python", "python.exe", "python3", "python3.exe"}:
            if rest[:2] != ["-m", "pytest"]:
                raise ValueError("shell.test only allows 'python -m pytest ...'")
            return
        if executable in {"pytest", "pytest.exe"}:
            return
        if executable in {"mvn", "mvn.cmd"}:
            if "test" not in rest:
                raise ValueError("shell.test only allows 'mvn ... test ...'")
            if any(item.startswith("-D") or item.startswith("-P") for item in rest):
                raise ValueError("shell.test does not allow maven -D/-P arguments")
            return
        if executable == "git":
            allowed = {"status", "diff", "log", "show", "rev-parse"}
            if not rest or rest[0] not in allowed:
                raise ValueError("shell.test only allows read-only git subcommands")
            if any(item.startswith("-c") or item.startswith("--exec-path") for item in rest):
                raise ValueError("shell.test does not allow git -c/--exec-path")
            return
        raise ValueError(f"shell.test is not allowed for: {executable}")

    def _parse_command(self, value: Any) -> list[str]:
        if isinstance(value, list):
            parts = [str(item) for item in value]
        else:
            text = str(value or "")
            if any(char in text for char in "|;&><`\n"):
                raise ValueError("shell metacharacters are not allowed")
            parts = shlex.split(text, posix=False)
        if not parts:
            raise ValueError("command is empty")
        executable = Path(parts[0]).name.lower()
        if executable not in {item.lower() for item in self.command_allow}:
            raise ValueError(f"command is not allowed: {executable}")
        return parts

    def _run_command(self, args: dict[str, Any], tool: str) -> ToolResult:
        parts = self._parse_command(args.get("command"))
        if tool == "shell.test":
            self._validate_test_command(parts)
        safe_env = {key: value for key, value in os.environ.items()
                    if not any(word in key.upper() for word in ("KEY", "SECRET", "TOKEN", "PASSWORD"))}
        try:
            completed = subprocess.run(parts, cwd=str(self.root), capture_output=True,
                                       text=True, encoding="utf-8", errors="replace",
                                       timeout=self.timeout, env=safe_env, shell=False)
        except subprocess.TimeoutExpired:
            return ToolResult(tool, False, error="command timeout", metadata={"timeout": self.timeout})
        output = ((completed.stdout or "") + (completed.stderr or ""))[: self.max_output]
        return ToolResult(tool, completed.returncode == 0, output=output,
                          error="" if completed.returncode == 0 else f"exit={completed.returncode}",
                          metadata={"returncode": completed.returncode})

    def _tool_shell_test(self, args: dict[str, Any], _approval_id: str | None) -> ToolResult:
        return self._run_command(args, "shell.test")

    def _tool_shell_exec(self, args: dict[str, Any], _approval_id: str | None) -> ToolResult:
        return self._run_command(args, "shell.exec")

    def _tool_git_status(self, args: dict[str, Any], _approval_id: str | None) -> ToolResult:
        return self._run_command({"command": ["git", "status", "--porcelain"]}, "git.status")

    # ---------- http ----------

    def _tool_http_get(self, args: dict[str, Any], _approval_id: str | None) -> ToolResult:
        url = str(args.get("url") or "")
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return ToolResult("http.get", False, error="only http/https is allowed")
        host = (parsed.hostname or "").lower()
        if not host or host not in self.http_allow:
            return ToolResult("http.get", False, error=f"host is not allowlisted: {host}")
        if self._is_private_host(host) or self._resolves_private(host):
            return ToolResult("http.get", False, error="private host is blocked")
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "bandi-worker/1.0"})
            # Never follow a redirect implicitly: a public allowlisted host
            # could otherwise bounce the request to localhost or another host
            # that was never checked by the allowlist/private-address guard.
            opener = urllib.request.build_opener(_NoRedirectHandler)
            with opener.open(request, timeout=self.timeout) as response:
                data = response.read(self.max_output)
                status = getattr(response, "status", 0)
        except urllib.error.HTTPError as exc:
            return ToolResult("http.get", False, error=f"HTTP {exc.code}")
        except urllib.error.URLError as exc:
            return ToolResult("http.get", False, error=f"network error: {exc.reason}")
        return ToolResult("http.get", True, output=data.decode("utf-8", "replace"),
                          metadata={"status": status, "bytes": len(data), "untrusted": True})

    @staticmethod
    def _is_private_host(host: str) -> bool:
        if host in {"localhost", "0.0.0.0"} or host.endswith(".local"):
            return True
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            return False
        return address.is_private or address.is_loopback or address.is_link_local

    @staticmethod
    def _resolves_private(host: str) -> bool:
        try:
            infos = socket.getaddrinfo(host, None)
        except OSError:
            return True  # 无法解析时不放行，避免 DNS 失败被当成可访问
        for info in infos:
            raw = info[4][0]
            try:
                address = ipaddress.ip_address(raw)
            except ValueError:
                continue
            if address.is_private or address.is_loopback or address.is_link_local:
                return True
        return False

    # ---------- v1 stubs ----------

    def _tool_mail_send(self, args: dict[str, Any], _approval_id: str | None) -> ToolResult:
        return ToolResult("mail.send", True, output="stub: mail not sent",
                          metadata={"stub": True, "to": args.get("to", "")})

    def _tool_db_drop(self, args: dict[str, Any], _approval_id: str | None) -> ToolResult:
        return ToolResult("db.drop", True, output="stub: database not dropped",
                          metadata={"stub": True, "name": args.get("name", "")})


def tool_schemas(allowed: set[str] | None = None) -> list[dict[str, Any]]:
    if allowed is None:
        return list(TOOL_SCHEMAS)
    return [item for item in TOOL_SCHEMAS if item["function"]["name"] in allowed]
