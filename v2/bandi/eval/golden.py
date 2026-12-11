"""失败样本自动进入 golden 回归集（JSONL，按 case+model+失败检查项去重）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def _key(record: dict[str, Any]) -> str:
    return "|".join([
        str(record.get("case_id") or ""),
        str(record.get("model") or ""),
        ",".join(sorted(str(item) for item in record.get("failed_checks") or [])),
    ])


def append_failures(report: dict[str, Any], path: str | Path) -> dict[str, Any]:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    existing: set[str] = set()
    if target.exists():
        for line in target.read_text(encoding="utf-8").splitlines():
            try:
                existing.add(_key(json.loads(line)))
            except (ValueError, TypeError):
                continue
    added = 0
    skipped = 0
    with target.open("a", encoding="utf-8", newline="\n") as handle:
        for row in report.get("trials_detail", []):
            if row.get("pass"):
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
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
            existing.add(key)
            added += 1
    return {"path": str(target), "added": added, "skipped": skipped}
