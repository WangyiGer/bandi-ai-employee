"""环境体检：项目换盘/换机后，一条命令看清缺什么。

只读检查，不启动服务、不改文件；`--json` 给机器读，默认给人读。
required 项失败时退出码为 1。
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
import urllib.request
from pathlib import Path

REQUIRED_ENV = ("FEISHU_APP_ID", "FEISHU_APP_SECRET",
                "FEISHU_OPERATOR_ALLOWLIST", "BANDI_M1_TOKEN")


def _add(checks: list[dict], check_id: str, ok: bool, detail: str,
         level: str = "required") -> None:
    checks.append({"id": check_id, "ok": bool(ok), "level": level, "detail": detail})


def _read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        values[name.strip()] = value.strip().strip('"').strip("'")
    return values


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _run(command: list[str], timeout: float = 15) -> tuple[int, str]:
    try:
        completed = subprocess.run(
            command, capture_output=True, text=True, timeout=timeout,
            encoding="utf-8", errors="replace",
        )
        return completed.returncode, (completed.stdout or "") + (completed.stderr or "")
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, f"{type(exc).__name__}: {exc}"


def check_layout(root: Path, checks: list[dict]) -> None:
    for relative in ("v2/bandi/__init__.py", "m1/pom.xml",
                     "vendor/m1-contract/FREEZE.sha256", "tools/resolve-m1-jar.ps1"):
        path = root / relative
        _add(checks, f"layout.{relative}", path.exists(),
             "存在" if path.exists() else f"缺少 {path}")
    _add(checks, "layout.v2.venv", (root / "v2/.venv/Scripts/python.exe").exists(),
         "v2/.venv 已创建" if (root / "v2/.venv/Scripts/python.exe").exists()
         else "缺少 v2/.venv（移动后需重建：python -m venv v2/.venv 并安装 requirements）")


def check_python(checks: list[dict]) -> None:
    version = ".".join(str(part) for part in sys.version_info[:3])
    _add(checks, "python.version", sys.version_info >= (3, 10),
         f"{sys.executable} ({version})")
    for module in ("lark_oapi", "requests"):
        try:
            import importlib.util
            found = importlib.util.find_spec(module) is not None
        except (ImportError, ValueError):
            found = False
        _add(checks, f"python.module.{module}", found,
             "可导入" if found else "未安装（pip install -r v2/requirements.txt）")
    try:
        import importlib.util
        found = importlib.util.find_spec("pytest") is not None
    except (ImportError, ValueError):
        found = False
    _add(checks, "python.module.pytest", found,
         "可导入" if found else "未安装（pip install pytest）", level="optional")


def check_java(root: Path, checks: list[dict]) -> None:
    java = shutil.which("java") or shutil.which("java.exe")
    if not java:
        _add(checks, "java.runtime", False, "PATH 中没有 java")
    else:
        code, output = _run([java, "-version"])
        match = re.search(r'version "([^"]+)"', output)
        _add(checks, "java.runtime", code == 0,
             f"{java} ({match.group(1) if match else 'unknown'})")
    candidates = sorted((root / "m1" / "target").glob("*-shaded.jar")) \
        if (root / "m1" / "target").exists() else []
    jar = root / "m1" / "target" / "m1.jar"
    if not jar.exists() and candidates:
        jar = candidates[0]
    _add(checks, "java.m1_jar", jar.exists(),
         f"{jar} ({jar.stat().st_size:,} 字节)" if jar.exists()
         else "缺少 m1.jar（先 mvn package：tools/mvn.ps1 -q package）")


def check_contracts(root: Path, checks: list[dict]) -> None:
    freeze = root / "vendor" / "m1-contract" / "FREEZE.sha256"
    if not freeze.exists():
        _add(checks, "contracts.freeze", False, "缺少 FREEZE.sha256")
        return
    bad: list[str] = []
    total = 0
    for line in freeze.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        expected, relative = parts[0], parts[1].strip()
        total += 1
        target = root / "vendor" / "m1-contract" / relative
        if not target.exists() or _sha256(target) != expected:
            bad.append(relative)
    _add(checks, "contracts.freeze", not bad and total > 0,
         f"{total} 个契约文件全部匹配" if not bad and total
         else f"{len(bad)} 个不匹配：{', '.join(bad[:5])}")


def check_config(root: Path, checks: list[dict]) -> None:
    env_path = root / "var" / "feishu-uat" / ".env"
    file_values = _read_env_file(env_path)
    _add(checks, "config.env_file", env_path.exists(),
         str(env_path) if env_path.exists() else "缺少 .env（飞书服务需要真实应用凭据）")
    for name in REQUIRED_ENV:
        value = os.environ.get(name, "").strip() or file_values.get(name, "")
        _add(checks, f"config.{name.lower()}", bool(value),
             f"已设置（长度 {len(value)}）" if value else f"缺少 {name}")
    token_file = root / "var" / "autostart" / "m1-token.txt"
    token = token_file.read_text(encoding="utf-8").strip() if token_file.exists() else ""
    env_token = file_values.get("BANDI_M1_TOKEN", "").strip()
    same = bool(token) and (not env_token or token == env_token)
    _add(checks, "config.m1_token_file", same,
         str(token_file) if same else "缺少 m1-token.txt 或与 .env 中 BANDI_M1_TOKEN 不一致")
    provider = (os.environ.get("FEISHU_AGENT_PROVIDER", "").strip()
                or file_values.get("FEISHU_AGENT_PROVIDER", ""))
    _add(checks, "config.agent_provider", bool(provider),
         f"provider={provider}" if provider else "未设置 FEISHU_AGENT_PROVIDER", level="optional")
    if provider == "openai":
        key_name = (os.environ.get("FEISHU_AGENT_API_KEY_ENV", "").strip()
                    or file_values.get("FEISHU_AGENT_API_KEY_ENV", "SENSENOVA_API_KEY"))
        key = os.environ.get(key_name, "").strip()
        _add(checks, f"config.{key_name.lower()}", bool(key),
             "已设置" if key else f"缺少 {key_name}（进程环境变量，不写入 .env）")


def check_runtime(root: Path, checks: list[dict], m1_url: str) -> None:
    health_url = f"{m1_url.rstrip('/')}/health"
    try:
        with urllib.request.urlopen(health_url, timeout=3) as response:
            payload = json.loads(response.read().decode("utf-8", "replace") or "{}")
        ok = str(payload.get("status", "")).lower() == "ok"
        _add(checks, "runtime.m1_health", ok,
             f"{health_url} -> {payload.get('status')}" if ok
             else f"{health_url} 返回异常：{payload}", level="optional")
    except Exception as exc:  # noqa: BLE001 - 未启动属于正常状态
        _add(checks, "runtime.m1_health", False,
             f"{health_url} 未连接（{type(exc).__name__}）；服务启动时会拉起", level="optional")

    heartbeat = root / "var" / "feishu-uat" / "service.heartbeat"
    if not heartbeat.exists():
        _add(checks, "runtime.feishu_heartbeat", False,
             "没有心跳文件（飞书服务未启动过）", level="optional")
    else:
        age = max(0.0, time.time() - heartbeat.stat().st_mtime)
        _add(checks, "runtime.feishu_heartbeat", age <= 30,
             f"心跳 {age:.0f}s 前" + ("" if age <= 30 else "（陈旧，服务可能已退出）"),
             level="optional")

    inbound = root / "var" / "feishu-uat" / "last-inbound.json"
    if not inbound.exists():
        _add(checks, "runtime.feishu_inbound", False,
             "从未收到入站消息：先在开发者后台订阅 im.message.receive_v1", level="optional")
    else:
        try:
            record = json.loads(inbound.read_text(encoding="utf-8")) or {}
        except (OSError, json.JSONDecodeError):
            record = {}
        age = max(0.0, time.time() - float(record.get("ts") or 0))
        allowed = record.get("allowed")
        detail = (f"累计 {record.get('total', '?')} 条，最近 {age:.0f}s 前，"
                  f"allowlist={'通过' if allowed else '拦截'}")
        _add(checks, "runtime.feishu_inbound", bool(allowed), detail, level="optional")


def check_git(root: Path, checks: list[dict]) -> None:
    code, head = _run(["git", "-C", str(root), "rev-parse", "--short", "HEAD"])
    if code != 0:
        _add(checks, "git.head", False, head.strip() or "不是 git 仓库", level="optional")
        return
    _add(checks, "git.head", True, head.strip(), level="optional")
    code, status = _run(["git", "-C", str(root), "status", "--porcelain"])
    dirty = [line for line in status.splitlines() if line.strip()]
    _add(checks, "git.clean", not dirty,
         "工作区干净" if not dirty else f"{len(dirty)} 个未提交改动", level="optional")


def run(root: Path, m1_url: str = "http://127.0.0.1:18080") -> dict:
    checks: list[dict] = []
    check_layout(root, checks)
    check_python(checks)
    check_java(root, checks)
    check_contracts(root, checks)
    check_config(root, checks)
    check_runtime(root, checks, m1_url)
    check_git(root, checks)
    required_failed = [item for item in checks
                       if item["level"] == "required" and not item["ok"]]
    return {
        "root": str(root),
        "ok": not required_failed,
        "required_failed": [item["id"] for item in required_failed],
        "checks": checks,
    }


def render(report: dict) -> str:
    lines = [f"项目根：{report['root']}", ""]
    for item in report["checks"]:
        mark = "OK  " if item["ok"] else ("FAIL" if item["level"] == "required" else "WARN")
        lines.append(f"[{mark}] {item['id']:<34} {item['detail']}")
    failed = report["required_failed"]
    lines.append("")
    lines.append("结论：" + ("必需项全部通过" if not failed
                             else f"缺少 {len(failed)} 个必需项：{', '.join(failed)}"))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bandi-doctor")
    parser.add_argument("--root", default=str(Path(__file__).resolve().parents[2]))
    parser.add_argument("--m1-url", default=os.environ.get("BANDI_M1_URL", "http://127.0.0.1:18080"))
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--out", default="", help="同时把 JSON 写到文件")
    args = parser.parse_args(argv)

    report = run(Path(args.root).resolve(), args.m1_url)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(render(report))
    if args.out:
        target = Path(args.out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())