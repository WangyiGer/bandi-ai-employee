"""运行配置：所有路径、开关都从这里取，避免代码里散落硬编码。"""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(os.environ.get("BANDI_ROOT", Path(__file__).resolve().parents[2])).resolve()
V2 = ROOT / "v2"
VAR = Path(os.environ.get("BANDI_VAR", ROOT / "var")).resolve()
CONTRACT_ROOT = Path(os.environ.get("BANDI_CONTRACT_ROOT", ROOT / "vendor" / "m1-contract")).resolve()

M1_URL = os.environ.get("BANDI_M1_URL", "http://127.0.0.1:18080")
M1_MODE = os.environ.get("BANDI_M1_MODE", "stub")
M1_TIMEOUT = float(os.environ.get("BANDI_M1_TIMEOUT", "15"))

GOVERNANCE_DB = VAR / "v2" / "governance.db"
QUEUE_ROOT = VAR / "v2" / "queue"
DEDUP_LEDGER = VAR / "v2" / "ledger" / "feishu-events.jsonl"
OUTBOX_DB = VAR / "v2" / "outbox.db"
SCHEDULER_DB = VAR / "v2" / "scheduler.db"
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
