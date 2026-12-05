from __future__ import annotations

from bandi.dispatch.queue import FileDispatchQueue
from bandi.feishu.outbox import DeadletterStore
from bandi.governance.store import GovernanceStore
from bandi.observability import snapshot


def test_snapshot_counts_queue_and_deadletter(tmp_path):
    queue = FileDispatchQueue(tmp_path / "queue")
    deadletter = DeadletterStore(tmp_path / "outbox.db")
    governance = GovernanceStore(tmp_path / "governance.db")
    result = snapshot(queue, deadletter, governance)
    assert result["queue"]["queued"] == 0
    assert result["queue"]["running"] == 0
    assert result["deadletter"]["count"] == 0
    assert result["metrics"]["runs"] == 0
    deadletter.close()
    governance.close()
