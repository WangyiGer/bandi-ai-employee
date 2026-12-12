"""飞书 UAT 启动前预检：只验证配置与依赖，不发送业务消息。

预检默认离线执行，适合在真实凭据尚未填入时先把缺项列清楚；加 ``--online``
才会调用飞书 tenant_access_token / bot info 接口，验证 App 凭据是否真实有效。
输出只包含环境变量名、长度和接口错误码，不打印 App Secret 或 token。
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Mapping

import requests

ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
OPEN_ID = re.compile(r"^ou_[A-Za-z0-9_-]+$")
DEFAULT_ENV_FILE = Path("var") / "feishu-uat" / ".env"


def load_env_file(path: str | Path) -> dict[str, str]:
    """读取 KEY=VALUE 文件；支持注释、export、单/双引号，不执行任何内容。"""
    values: dict[str, str] = {}
    env_path = Path(path)
    if not env_path.is_file():
        return values
    for raw in env_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not ENV_KEY.match(key):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    return values


def build_env(file_values: Mapping[str, str], process: Mapping[str, str] | None = None) -> dict[str, str]:
    """进程环境优先，文件只补缺；与 open-feishu-service.ps1 的加载顺序一致。"""
    merged = dict(file_values)
    for key, value in (os.environ if process is None else process).items():
        if value:
            merged[key] = value
    return merged


def _check(check_id: str, ok: bool, detail: str, level: str = "required",
           skipped: bool = False) -> dict[str, Any]:
    return {
        "id": check_id,
        "ok": bool(ok),
        "level": level,
        "status": "skip" if skipped else ("pass" if ok else "fail"),
        "detail": detail,
    }


def _masked_length(value: str) -> str:
    return f"已设置（长度 {len(value)}）" if value else "未设置"


def validate_config(env: Mapping[str, str], *, env_file_exists: bool = True) -> list[dict[str, Any]]:
    app_id = (env.get("FEISHU_APP_ID") or "").strip()
    secret = (env.get("FEISHU_APP_SECRET") or "").strip()
    allowlist = [
        item.strip()
        for item in (env.get("FEISHU_OPERATOR_ALLOWLIST") or "").split(",")
        if item.strip()
    ]
    checks: list[dict[str, Any]] = [
        _check(
            "env.file",
            env_file_exists,
            "已找到 .env" if env_file_exists else "缺少 .env 文件（进程环境完整时可继续）",
            level="optional",
        ),
        _check("env.app_id", bool(app_id), "已设置" if app_id else "缺少 FEISHU_APP_ID"),
        _check(
            "env.app_secret",
            bool(secret),
            _masked_length(secret),
        ),
        _check(
            "env.operator_allowlist",
            bool(allowlist) and all(OPEN_ID.match(item) for item in allowlist),
            f"{len(allowlist)} 个操作人" if allowlist else "缺少 FEISHU_OPERATOR_ALLOWLIST",
        ),
    ]
    if app_id:
        checks.append(_check(
            "env.app_id_format",
            app_id.startswith("cli_"),
            "格式以 cli_ 开头" if app_id.startswith("cli_") else "格式异常：飞书 App ID 通常以 cli_ 开头",
        ))
    bad_ids = [item for item in allowlist if not OPEN_ID.match(item)]
    if bad_ids:
        checks.append(_check(
            "env.operator_allowlist_format",
            False,
            f"{len(bad_ids)} 项不是 ou_ 开头的 open_id",
        ))
    provider = (env.get("FEISHU_AGENT_PROVIDER") or "openai").strip().lower()
    checks.append(_check(
        "env.provider",
        provider in {"ollama", "openai"},
        f"provider={provider}",
    ))
    if provider == "openai":
        key_env = (env.get("FEISHU_AGENT_API_KEY_ENV") or "SENSENOVA_API_KEY").strip()
        checks.append(_check(
            "env.provider_key",
            bool((env.get(key_env) or "").strip()),
            f"{key_env} 已设置" if (env.get(key_env) or "").strip() else f"缺少 {key_env}",
        ))
        checks.append(_check(
            "env.agent_model",
            bool((env.get("FEISHU_AGENT_MODEL") or "").strip()),
            (env.get("FEISHU_AGENT_MODEL") or "缺少 FEISHU_AGENT_MODEL"),
            level="optional",
        ))
    else:
        checks.append(_check(
            "env.agent_model",
            bool((env.get("FEISHU_AGENT_MODEL") or "qwen3:4b").strip()),
            (env.get("FEISHU_AGENT_MODEL") or "qwen3:4b"),
            level="optional",
        ))
    lark_available = False
    try:
        lark_available = importlib.util.find_spec("lark_oapi") is not None
    except (ImportError, ValueError):
        lark_available = False
    checks.append(_check(
        "env.lark_oapi",
        lark_available,
        "lark-oapi 可导入" if lark_available else "缺少 lark-oapi；请安装 v2/requirements.txt",
    ))
    return checks


def _response_json(response: Any) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def check_feishu_online(env: Mapping[str, str], *,
                        session: Any | None = None,
                        timeout: float = 8.0) -> list[dict[str, Any]]:
    """调用飞书开放接口验证凭据；不发送任何消息。"""
    app_id = (env.get("FEISHU_APP_ID") or "").strip()
    secret = (env.get("FEISHU_APP_SECRET") or "").strip()
    if not app_id or not secret:
        return [_check(
            "feishu.credentials",
            False,
            "缺少 App ID 或 App Secret，跳过在线验证",
            skipped=True,
        )]
    domain = (env.get("FEISHU_DOMAIN") or "https://open.feishu.cn").rstrip("/")
    http = session or requests
    checks: list[dict[str, Any]] = []
    try:
        token_response = http.post(
            f"{domain}/open-apis/auth/v3/tenant_access_token/internal",
            json={"app_id": app_id, "app_secret": secret},
            timeout=timeout,
        )
        token_payload = _response_json(token_response)
        code = token_payload.get("code", getattr(token_response, "status_code", 0))
        token = str(token_payload.get("tenant_access_token") or "")
        checks.append(_check(
            "feishu.tenant_token",
            code == 0 and bool(token),
            "tenant_access_token 获取成功" if code == 0 and token else
            f"获取失败：code={code} msg={token_payload.get('msg', '')}",
        ))
    except requests.RequestException as exc:
        checks.append(_check("feishu.tenant_token", False, f"请求失败：{type(exc).__name__}"))
        return checks
    if not token:
        checks.append(_check("feishu.bot_info", False, "没有可用 token，跳过 bot 校验", skipped=True))
        return checks
    headers = {"Authorization": f"Bearer {token}"}
    try:
        bot_response = http.get(
            f"{domain}/open-apis/bot/v3/info",
            headers=headers,
            timeout=timeout,
        )
        bot_payload = _response_json(bot_response)
        code = bot_payload.get("code", getattr(bot_response, "status_code", 0))
        bot = bot_payload.get("bot") if isinstance(bot_payload.get("bot"), dict) else {}
        checks.append(_check(
            "feishu.bot_info",
            code == 0,
            f"bot={bot.get('app_name', '')}".strip() if code == 0 else
            f"bot info 失败：code={code} msg={bot_payload.get('msg', '')}",
        ))
    except requests.RequestException as exc:
        checks.append(_check("feishu.bot_info", False, f"请求失败：{type(exc).__name__}"))
    try:
        chat_response = http.get(
            f"{domain}/open-apis/im/v1/chats?page_size=1",
            headers=headers,
            timeout=timeout,
        )
        chat_payload = _response_json(chat_response)
        chat_code = chat_payload.get("code", getattr(chat_response, "status_code", 0))
        checks.append(_check(
            "feishu.chat_scope",
            chat_code == 0,
            "im:chat:readonly 可用" if chat_code == 0 else
            f"聊天列表不可用（不阻断启动）：code={chat_code} msg={chat_payload.get('msg', '')}",
            level="optional",
        ))
    except requests.RequestException as exc:
        checks.append(_check(
            "feishu.chat_scope", False, f"请求失败：{type(exc).__name__}", level="optional",
        ))
    return checks


def check_m1(env: Mapping[str, str], *,
             session: Any | None = None,
             timeout: float = 5.0,
             required: bool = False) -> list[dict[str, Any]]:
    """可选检查 M1：未启动时只提示，不阻断预检。"""
    base = (env.get("BANDI_M1_URL") or "http://127.0.0.1:18080").rstrip("/")
    http = session or requests
    level = "required" if required else "optional"
    try:
        response = http.get(f"{base}/health", timeout=timeout)
        payload = _response_json(response)
    except requests.RequestException as exc:
        if required:
            return [_check(
                "m1.health",
                False,
                f"M1 未连接：{type(exc).__name__}",
                level="required",
            )]
        return [_check(
            "m1.health",
            True,
            f"未连接（服务启动时会拉起）：{type(exc).__name__}",
            level="optional",
            skipped=True,
        )]
    status = str(payload.get("status") or "")
    checks = [_check(
        "m1.health",
        status == "ok",
        f"status={status or 'empty'}",
        level=level,
    )]
    token = (env.get("BANDI_M1_TOKEN") or "").strip()
    if status == "ok" and not token:
        checks.append(_check(
            "m1.token",
            False,
            "M1 在线但未设置 BANDI_M1_TOKEN",
            level=level,
        ))
    elif status == "ok" and token:
        try:
            auth_response = http.get(
                f"{base}/admin/halt",
                headers={"Authorization": f"Bearer {token}"},
                timeout=timeout,
            )
            auth_payload = _response_json(auth_response)
            checks.append(_check(
                "m1.token",
                getattr(auth_response, "status_code", 0) == 200 and "halted" in auth_payload,
                "Bearer token 验证通过" if getattr(auth_response, "status_code", 0) == 200
                else f"token 验证失败：HTTP {getattr(auth_response, 'status_code', 0)}",
                level=level,
            ))
        except requests.RequestException as exc:
            checks.append(_check(
                "m1.token", False, f"token 请求失败：{type(exc).__name__}", level=level,
            ))
    return checks


def run_preflight(env_file: str | Path, *, online: bool = False,
                  require_m1: bool = False, timeout: float = 8.0,
                  session: Any | None = None,
                  process: Mapping[str, str] | None = None) -> dict[str, Any]:
    path = Path(env_file).resolve()
    file_values = load_env_file(path)
    env = build_env(file_values, process)
    checks = validate_config(env, env_file_exists=path.is_file())
    if online:
        checks.extend(check_feishu_online(env, session=session, timeout=timeout))
        checks.extend(check_m1(env, session=session, timeout=min(timeout, 5.0), required=require_m1))
    ok = all(item["ok"] for item in checks if item["level"] == "required")
    return {
        "ok": ok,
        "env_file": str(path),
        "online": bool(online),
        "checks": checks,
    }


def render_text(report: Mapping[str, Any]) -> str:
    lines = [f"飞书 UAT 预检：{'通过' if report['ok'] else '未通过'}", f"配置文件：{report['env_file']}"]
    for item in report["checks"]:
        mark = {"pass": "OK", "fail": "FAIL", "skip": "SKIP"}.get(item["status"], item["status"])
        lines.append(f"[{mark}] {item['id']}: {item['detail']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="飞书 UAT 启动前预检")
    parser.add_argument("--env-file", default=str(DEFAULT_ENV_FILE), help=".env 路径")
    parser.add_argument("--online", action="store_true", help="调用飞书接口验证 App 凭据")
    parser.add_argument("--require-m1", action="store_true", help="M1 未启动视为失败")
    parser.add_argument("--timeout", type=float, default=8.0, help="在线请求超时秒数")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--report", default="", help="可选：把 JSON 结果写入指定文件")
    args = parser.parse_args(argv)
    report = run_preflight(
        args.env_file,
        online=args.online,
        require_m1=args.require_m1,
        timeout=args.timeout,
    )
    text = json.dumps(report, ensure_ascii=False, indent=2) if args.json else render_text(report)
    if args.report:
        report_path = Path(args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(text)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
