"""确定性场景脚本：本地替代云端模型，用来复现 turn_end 与故障注入路径。"""

from __future__ import annotations

from typing import Any

from ..dispatch.models import Dispatch

DANGEROUS_WORDS = ("删", "delete", "drop", "发布上线", "rm -rf")


def default_scenario(dispatch: Dispatch) -> dict[str, Any]:
    text = dispatch.task_text()
    steps: list[dict[str, Any]] = [
        {"type": "log", "level": "info", "message": f"worker start {dispatch.dispatch_id}"},
        {"type": "turn", "text": f"读取任务：{text[:60]}"},
        {"type": "tool", "tool": "fs.read", "args": {"path": "README.md"}},
        {"type": "tool", "tool": "fs.write",
         "args": {"path": f"var/v2/work/{dispatch.dispatch_id}.md"}},
    ]
    if any(word in text for word in DANGEROUS_WORDS):
        temp_path = f"var/v2/tmp/{dispatch.dispatch_id}.log"
        steps.append({"type": "tool", "tool": "fs.write",
                      "args": {"path": temp_path, "content": "disposable scheduler probe\n"}})
        steps.append({"type": "tool", "tool": "fs.delete", "args": {"path": temp_path}})
    steps.append({"type": "turn_end", "reason": {"kind": "completed"}})
    return {"name": dispatch.dispatch_id, "steps": steps}


def failed_scenario(kind: str = "failed") -> dict[str, Any]:
    return {
        "name": "failed-case",
        "steps": [
            {"type": "log", "level": "warn", "message": "this goes to stderr only"},
            {"type": "turn_end", "reason": {"kind": kind}},
        ],
    }
