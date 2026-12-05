"""只读观测快照：队列深度、死信数、治理指标。不写业务状态。"""

from __future__ import annotations

from typing import Any


def snapshot(queue, deadletter_store, governance_store) -> dict[str, Any]:
    metrics = governance_store.metrics()
    return {
        "queue": {
            "queued": len(queue.list_by_status("queued")),
            "running": queue.count_running(),
            "awaiting_approval": len(queue.list_by_status("awaiting_approval")),
            "done": len(queue.list_by_status("done")),
            "dead": len(queue.list_by_status("dead")),
        },
        "deadletter": {"count": len(deadletter_store.list())},
        "metrics": metrics,
    }
