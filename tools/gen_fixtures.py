"""生成 14 个 golden fixtures 与 FREEZE.sha256。

用法：
    python tools/gen_fixtures.py
必须在仓库根目录执行；生成后 Java / Python 两端都读同一份 fixture。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "v2"))

from bandi import conformance  # noqa: E402
from bandi.contract import compute_freeze, load_contract  # noqa: E402
from bandi.jcs import sha256_hex  # noqa: E402

CONTRACT_ROOT = ROOT / "vendor" / "m1-contract"
FIXTURES = CONTRACT_ROOT / "fixtures"


def dump(path: Path, value) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def fixture(name: str, op: str, payload: dict, expected: dict) -> dict:
    return {
        "name": name,
        "op": op,
        "input": payload,
        "expected": expected,
        "expected_sha256": sha256_hex(expected),
    }


def main() -> int:
    contract = load_contract(CONTRACT_ROOT)
    tools = {"tools": list(contract.tools)}
    FIXTURES.mkdir(parents=True, exist_ok=True)

    dispatch = {
        "dispatch_id": "dsp-20261205-0001",
        "source": "feishu",
        "assignee": "coder-01",
        "requester": "ou_owner_01",
        "priority": 5,
        "task": {
            "title": "修复登录页报错",
            "text": "把登录页的报错修一下，别动支付模块",
            "boundary": {
                "allow": ["v2/login/**", "docs/**"],
                "deny": ["vendor/**"],
            },
        },
    }

    cases = [
        fixture(
            "001_idempotency_key",
            "idempotency_key",
            {"dispatch": dispatch},
            {"idempotency_key": conformance.idempotency_key(dispatch)},
        ),
        fixture(
            "002_canonical_echo",
            "canonical_echo",
            {
                "z": 1,
                "a": "中文\u0001emoji🚀",
                "nested": {"b": [1, 2, 3], "a": True},
                "empty": {},
                "nil": None,
            },
            {
                "z": 1,
                "a": "中文\u0001emoji🚀",
                "nested": {"b": [1, 2, 3], "a": True},
                "empty": {},
                "nil": None,
            },
        ),
        fixture(
            "003_transition_allowed",
            "transition",
            {"from": "created", "to": "running"},
            {"allowed": True, "reason": "ok"},
        ),
        fixture(
            "004_transition_forbidden",
            "transition",
            {"from": "outcome_unknown", "to": "running"},
            {"allowed": False, "reason": "forbidden"},
        ),
        fixture(
            "005_transition_illegal",
            "transition",
            {"from": "succeeded", "to": "running"},
            {"allowed": False, "reason": "illegal"},
        ),
        fixture(
            "006_budget_reserve_ok",
            "budget_reserve",
            {"limit": 500000, "spent": 100000, "reserved": 50000, "request": 200000},
            {"ok": True, "reserved_after": 250000, "remaining": 150000},
        ),
        fixture(
            "007_budget_reserve_insufficient",
            "budget_reserve",
            {"limit": 500000, "spent": 100000, "reserved": 50000, "request": 400000},
            {
                "ok": False,
                "error": "budget_exceeded",
                "available": 350000,
                "requested": 400000,
            },
        ),
        fixture(
            "008_budget_charge",
            "budget_charge",
            {"limit": 500000, "spent": 0, "reserved": 200000, "charge": 132000},
            {
                "ok": True,
                "spent_after": 132000,
                "reserved_after": 0,
                "remaining": 368000,
                "released": 68000,
            },
        ),
        fixture(
            "009_pep_allow",
            "pep",
            {"capability_tier": 2, "tool": "fs.write"},
            {"decision": "allowed", "tool": "fs.write", "min_tier": 1},
        ),
        fixture(
            "010_pep_approval",
            "pep",
            {"capability_tier": 2, "tool": "fs.delete"},
            {"decision": "approval_required", "tool": "fs.delete", "min_tier": 2},
        ),
        fixture(
            "011_pep_deny",
            "pep",
            {"capability_tier": 0, "tool": "shell.exec"},
            {
                "decision": "denied",
                "reason": "capability_tier",
                "tool": "shell.exec",
                "min_tier": 2,
            },
        ),
        fixture(
            "012_finish_outcome_unknown",
            "finish_plan",
            {
                "requested_outcome": "succeeded",
                "attempts": [
                    {"attempt_no": 1, "status": "acked"},
                    {"attempt_no": 2, "status": "issued"},
                ],
            },
            {
                "status": "outcome_unknown",
                "reason": "unacked_attempts",
                "unacked": [2],
            },
        ),
        fixture(
            "013_finish_clean",
            "finish_plan",
            {
                "requested_outcome": "succeeded",
                "attempts": [
                    {"attempt_no": 1, "status": "acked"},
                    {"attempt_no": 2, "status": "acked"},
                ],
            },
            {"status": "succeeded", "reason": "all_receipts_acked"},
        ),
        fixture(
            "014_audit_digest",
            "audit_digest",
            {
                "run_id": "run-01JC8Q2H00000000",
                "seq_no": 4,
                "event_type": "finished",
                "payload": {"outcome": "succeeded", "charge_micro_usd": 132000, "备注": "中文也要逐字节一致"},
                "prev_digest": "b71e0c" + "0" * 58,
            },
            {
                "digest": conformance.audit_digest(
                    "run-01JC8Q2H00000000",
                    4,
                    "finished",
                    {
                        "outcome": "succeeded",
                        "charge_micro_usd": 132000,
                        "备注": "中文也要逐字节一致",
                    },
                    "b71e0c" + "0" * 58,
                )
            },
        ),
    ]

    for case in cases:
        dump(FIXTURES / f"{case['name']}.json", case)

    freeze = compute_freeze(CONTRACT_ROOT)
    lines = [f"{digest}  {name}" for name, digest in sorted(freeze.items())]
    (CONTRACT_ROOT / "FREEZE.sha256").write_text(
        "\n".join(lines) + "\n", encoding="utf-8", newline="\n"
    )
    print(f"fixtures={len(cases)} frozen_files={len(freeze)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
