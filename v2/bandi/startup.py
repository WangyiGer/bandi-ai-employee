"""启动前配置校验：缺配置快速失败，错误信息不包含任何密钥值。"""

from __future__ import annotations

import os
from pathlib import Path

from . import config
from .contract import ContractError, load_contract, verify_freeze


def validate(*, require_feishu: bool = False, require_model: bool = False,
             require_m1_token: bool = False, check_contract: bool = True) -> dict:
    errors: list[str] = []
    checks: list[dict] = []

    try:
        config.ensure_dirs()
        checks.append({"name": "var_dirs", "ok": True})
    except OSError as exc:
        errors.append(f"cannot create var directories: {exc}")
        checks.append({"name": "var_dirs", "ok": False})

    for path in (config.ROOT, config.CONTRACT_ROOT):
        ok = Path(path).exists()
        checks.append({"name": f"path:{Path(path).name}", "ok": ok})
        if not ok:
            errors.append(f"path missing: {path}")

    if check_contract:
        try:
            contract = load_contract(config.CONTRACT_ROOT)
            drift = verify_freeze(config.CONTRACT_ROOT)
            ok = not drift
            checks.append({"name": "contract_freeze", "ok": ok,
                           "version": contract.version,
                           "drift": drift})
            if drift:
                errors.append(f"contract freeze drift: {', '.join(drift)}")
        except ContractError as exc:
            checks.append({"name": "contract_freeze", "ok": False})
            errors.append(str(exc))

    if require_feishu:
        ok = bool(config.FEISHU_APP_ID and config.FEISHU_APP_SECRET)
        checks.append({"name": "feishu_credentials", "ok": ok})
        if not ok:
            errors.append("FEISHU_APP_ID / FEISHU_APP_SECRET are not configured")
        if not config.feishu_operator_allowlist():
            errors.append("FEISHU_OPERATOR_ALLOWLIST is empty (approval operator unchecked)")

    if require_model:
        ok = bool(os.environ.get("DEEPSEEK_API_KEY"))
        checks.append({"name": "deepseek_key", "ok": ok})
        if not ok:
            errors.append("DEEPSEEK_API_KEY is not configured")

    if require_m1_token:
        ok = bool(config.M1_TOKEN)
        checks.append({"name": "m1_token", "ok": ok})
        if not ok:
            errors.append("BANDI_M1_TOKEN is required when M1 HTTP is used")

    if os.environ.get("BANDI_SCHEDULER_AGENT", "").strip().lower() in ("1", "true", "yes"):
        provider = os.environ.get("FEISHU_AGENT_PROVIDER", "").strip()
        checks.append({"name": "scheduler_agent", "ok": bool(provider)})
        if not provider:
            errors.append("BANDI_SCHEDULER_AGENT=1 requires FEISHU_AGENT_PROVIDER")

    return {"ok": not errors, "errors": errors, "checks": checks}
