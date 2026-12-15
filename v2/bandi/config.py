"""运行配置：所有路径、开关都从这里取，避免代码里散落硬编码。"""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(os.environ.get("BANDI_ROOT", Path(__file__).resolve().parents[2])).resolve()
V2 = ROOT / "v2"
VAR = Path(os.environ.get("BANDI_VAR", ROOT / "var")).resolve()
FEISHU_UAT_DIR = Path(os.environ.get("BANDI_FEISHU_UAT_DIR", ROOT / "var" / "feishu-uat")).resolve()
CONTRACT_ROOT = Path(os.environ.get("BANDI_CONTRACT_ROOT", ROOT / "vendor" / "m1-contract")).resolve()

M1_URL = os.environ.get("BANDI_M1_URL", "http://127.0.0.1:18080")
M1_MODE = os.environ.get("BANDI_M1_MODE", "stub")
M1_TIMEOUT = float(os.environ.get("BANDI_M1_TIMEOUT", "15"))
M1_TOKEN = os.environ.get("BANDI_M1_TOKEN", "").strip()
# Explicit host allowlist for http.get; empty means the tool is unavailable.
HTTP_ALLOW = tuple(
    item.strip().lower()
    for item in os.environ.get("BANDI_HTTP_ALLOW", "").split(",")
    if item.strip()
)

FEISHU_APP_ID = os.environ.get("FEISHU_APP_ID", "")
FEISHU_APP_SECRET = os.environ.get("FEISHU_APP_SECRET", "")
FEISHU_DOMAIN = os.environ.get("FEISHU_DOMAIN", "https://open.feishu.cn")
FEISHU_ENCRYPT_KEY = os.environ.get("FEISHU_ENCRYPT_KEY", "")
FEISHU_VERIFICATION_TOKEN = os.environ.get("FEISHU_VERIFICATION_TOKEN", "")
FEISHU_RECEIVE_ID_TYPE = os.environ.get("FEISHU_RECEIVE_ID_TYPE", "")
FEISHU_LOG_LEVEL = os.environ.get("FEISHU_LOG_LEVEL", "INFO")
FEISHU_OPERATOR_ALLOWLIST = os.environ.get("FEISHU_OPERATOR_ALLOWLIST", "")
FEISHU_HEARTBEAT = Path(os.environ.get(
    "BANDI_FEISHU_HEARTBEAT", FEISHU_UAT_DIR / "service.heartbeat")).resolve()
# 最近一条入站消息快照：用来区分「事件订阅没开」和「allowlist 拦了」。
FEISHU_INBOUND = Path(os.environ.get(
    "BANDI_FEISHU_INBOUND", FEISHU_UAT_DIR / "last-inbound.json")).resolve()


def feishu_operator_allowlist() -> set[str]:
    """允许操作审批卡/派活的 open_id 集合；空集合表示未启用白名单。"""
    return {item.strip() for item in FEISHU_OPERATOR_ALLOWLIST.split(",") if item.strip()}

GOVERNANCE_DB = VAR / "v2" / "governance.db"
QUEUE_ROOT = VAR / "v2" / "queue"
DEDUP_LEDGER = VAR / "v2" / "ledger" / "feishu-events.jsonl"
OUTBOX_DB = VAR / "v2" / "outbox.db"
SCHEDULER_DB = VAR / "v2" / "scheduler.db"
FEISHU_AGENT_DB = VAR / "v2" / "feishu-agent-tasks.db"
DELIVERY_DIR = VAR / "delivery"
AUDIT_DIR = VAR / "m1" / "audit"

DEDUP_MAX_BYTES = int(os.environ.get("BANDI_DEDUP_MAX_BYTES", str(8 * 1024 * 1024)))
OTHER_LEDGER_MAX_BYTES = int(os.environ.get("BANDI_LEDGER_MAX_BYTES", str(2 * 1024 * 1024)))
LEDGER_KEEP_DAYS = int(os.environ.get("BANDI_LEDGER_KEEP_DAYS", "7"))

POOL_SIZE = int(os.environ.get("BANDI_POOL_SIZE", "2"))
DEFAULT_BUDGET_MICRO_USD = int(os.environ.get("BANDI_DEFAULT_BUDGET", "500000"))


def ensure_dirs() -> None:
    for path in (VAR, VAR / "v2", QUEUE_ROOT, DEDUP_LEDGER.parent, DELIVERY_DIR, AUDIT_DIR):
        path.mkdir(parents=True, exist_ok=True)
