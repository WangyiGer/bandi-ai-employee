"""失败样本自动进入 golden 回归集（JSONL，按 case+model+失败检查项去重）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

INFRA_STATUSES = {"eval_error"}
INFRA_REASONS = {"provider_error"}


def _key(record: dict[str, Any]) -> str:
    return "|".join([
        str(record.get("case_id") or ""),
        str(record.get("model") or ""),
        ",".join(sorted(str(item) for item in record.get("failed_checks") or [])),
    ])


def append_failures(report: dict[str, Any], path: str | Path) -> dict[str, Any]:
    target = Path(path)
    existing: set[str] = set()
    if target.exists():
        for line in target.read_text(encoding="utf-8").splitlines():
            try:
                existing.add(_key(json.loads(line)))
            except (ValueError, TypeError):
                continue
    added = 0
    skipped = 0
    pending: list[dict[str, Any]] = []
    for row in report.get("trials_detail", []):
        if row.get("pass"):
            continue
        if row.get("status") in INFRA_STATUSES or row.get("reason") in INFRA_REASONS:
            continue
        failed = [check["kind"] for check in row.get("checks", []) if not check.get("pass")]
        record = {
            "when": report.get("when"),
            "case_id": row.get("case_id"),
            "category": row.get("category"),
            "model": report.get("model"),
            "run_id": row.get("run_id"),
            "status": row.get("status"),
            "reason": row.get("reason"),
            "error": row.get("error"),
            "failed_checks": failed,
            "final_content": row.get("final_content", "")[:1000],
            "work_dir": row.get("work_dir"),
        }
        key = _key(record)
        if key in existing:
            skipped += 1
            continue
        pending.append(record)
        existing.add(key)
    if pending:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8", newline="\n") as handle:
            for record in pending:
                handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
                added += 1
    return {"path": str(target), "added": added, "skipped": skipped}
