"""Headless Agent 脚本入口：stdout 只输出 JSONL 事件，stderr 只当日志。"""

from __future__ import annotations

import argparse
import json
import os
import sys


def emit(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", required=True)
    args = parser.parse_args()
    with open(args.scenario, "r", encoding="utf-8") as handle:
        scenario = json.load(handle)
    steps = scenario.get("steps") or []
    if not steps:
        steps = [{"type": "turn_end", "reason": {"kind": "completed"}}]
    fault_after_tool = os.environ.get("BANDI_FAULT_AFTER_TOOL") == "1"
    for step in steps:
        kind = step.get("type")
        if kind == "log":
            print(f"[agent] {step.get('level', 'info')}: {step.get('message', '')}", file=sys.stderr)
            continue
        if kind == "turn":
            emit({"type": "turn", "text": step.get("text", "")})
            continue
        if kind == "tool":
            emit({"type": "tool_call", "tool": step.get("tool"), "args": step.get("args") or {}})
            if fault_after_tool:
                # 模拟“已经调出去、回执还没回来”的崩溃窗口
                os._exit(9)
            continue
        if kind == "crash":
            os._exit(9)
        if kind == "turn_end":
            emit({"type": "turn_end", "reason": step.get("reason") or {"kind": "completed"}})
            return 0
        print(f"[agent] unknown step: {kind}", file=sys.stderr)
    emit({"type": "turn_end", "reason": {"kind": "missing_turn_end"}})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
