from __future__ import annotations

from pathlib import Path

from bandi.dispatch.models import from_text
from bandi.dispatch.queue import FileDispatchQueue
from bandi.feishu.outbox import CardOutbox, DeadletterStore
from bandi.feishu.transport import FakeTransport
from bandi.governance.gate import GovernanceGate
from bandi.governance.store import GovernanceStore
from bandi.m1client import StubM1Client
from bandi.scheduler.scheduler import PendingStore, Scheduler
from bandi.worker.tools.executor import ToolExecutor


def build(tmp_path: Path, pool_size: int = 2):
    store = GovernanceStore(tmp_path / "governance.db")
    queue = FileDispatchQueue(tmp_path / "queue")
    transport = FakeTransport()
    outbox = CardOutbox(transport, DeadletterStore(tmp_path / "outbox.db"))
    client = StubM1Client()
    pending = PendingStore(tmp_path / "scheduler.db")
    scheduler = Scheduler(queue, client, GovernanceGate(store), outbox, store,
                          pool_size=pool_size, pending_store=pending, run_agent=False)
    return scheduler, queue, client, store, transport, pending


def test_tick_runs_dispatch_to_success(tmp_path):
    scheduler, queue, client, store, transport, pending = build(tmp_path)
    dispatch = from_text("修复登录页", source="verify")
    queue.submit(dispatch)
    assert scheduler.tick() == 1
    payload = queue.find(dispatch.dispatch_id)
    assert payload["_queue"]["status"] == "done"
    run = client.get_run(payload["_queue"]["run_id"])
    assert run["status"] == "succeeded"
    assert store.metrics()["runs"] == 1
    assert transport.sent


def test_real_scheduler_executes_tools_and_never_claims_tests(tmp_path):
    (tmp_path / "README.md").write_text("hello\n", encoding="utf-8")
    store = GovernanceStore(tmp_path / "governance.db")
    queue = FileDispatchQueue(tmp_path / "queue")
    transport = FakeTransport()
    outbox = CardOutbox(transport, DeadletterStore(tmp_path / "outbox.db"))
    client = StubM1Client()
    pending = PendingStore(tmp_path / "scheduler.db")
    executor = ToolExecutor(tmp_path, allow=["README.md", "var/v2"], deny=[".git"])
    scheduler = Scheduler(queue, client, GovernanceGate(store), outbox, store,
                          pool_size=2, pending_store=pending, run_agent=True,
                          executor=executor)
    dispatch = from_text("修复登录页", source="verify")
    queue.submit(dispatch)
    assert scheduler.tick() == 1
    assert (tmp_path / "var" / "v2" / "work" / f"{dispatch.dispatch_id}.md").is_file()
    assert queue.find(dispatch.dispatch_id)["_queue"]["status"] == "done"
    assert "全绿" not in str(transport.sent[-1]["card"])


def test_dangerous_dispatch_waits_for_approval_then_approved(tmp_path):
    scheduler, queue, client, store, transport, pending = build(tmp_path)
    dispatch = from_text("删掉旧日志", source="verify")
    queue.submit(dispatch)
    scheduler.tick()
    payload = queue.find(dispatch.dispatch_id)
    assert payload["_queue"]["status"] == "awaiting_approval"
    run_id = payload["_queue"]["run_id"]
    approval_id = payload["_queue"]["approval_id"]
    assert client.get_run(run_id)["status"] == "waiting_approval"

    client.resolve_approval(run_id, approval_id, "approved", "ou_owner", f"ap-{run_id}")
    result = scheduler.on_approval_resolved(run_id, approval_id, "approved", "ou_owner")
    assert result["status"] == "succeeded"
    assert queue.find(dispatch.dispatch_id)["_queue"]["status"] == "done"


def test_dangerous_dispatch_denied(tmp_path):
    scheduler, queue, client, store, transport, pending = build(tmp_path)
    dispatch = from_text("删掉旧日志", source="verify")
    queue.submit(dispatch)
    scheduler.tick()
    payload = queue.find(dispatch.dispatch_id)
    run_id = payload["_queue"]["run_id"]
    approval_id = payload["_queue"]["approval_id"]

    client.resolve_approval(run_id, approval_id, "denied", "ou_owner", f"ap-{run_id}")
    result = scheduler.on_approval_resolved(run_id, approval_id, "denied", "ou_owner")
    assert result["reason"] == "denied"
    assert queue.find(dispatch.dispatch_id)["_queue"]["status"] == "dead"
    assert client.get_run(run_id)["status"] == "cancelled"


def test_real_dangerous_approval_deletes_only_after_resolution(tmp_path):
    (tmp_path / "README.md").write_text("hello\n", encoding="utf-8")
    store = GovernanceStore(tmp_path / "governance.db")
    queue = FileDispatchQueue(tmp_path / "queue")
    transport = FakeTransport()
    outbox = CardOutbox(transport, DeadletterStore(tmp_path / "outbox.db"))
    client = StubM1Client()
    pending = PendingStore(tmp_path / "scheduler.db")
    executor = ToolExecutor(tmp_path, allow=["README.md", "var/v2"], deny=[".git"])
    scheduler = Scheduler(queue, client, GovernanceGate(store), outbox, store,
                          pool_size=2, pending_store=pending, run_agent=True,
                          executor=executor)
    dispatch = from_text("删掉旧日志", source="verify")
    queue.submit(dispatch)
    scheduler.tick()
    payload = queue.find(dispatch.dispatch_id)
    run_id = payload["_queue"]["run_id"]
    approval_id = payload["_queue"]["approval_id"]
    temp_path = tmp_path / "var" / "v2" / "tmp" / f"{dispatch.dispatch_id}.log"
    assert temp_path.is_file()

    client.resolve_approval(run_id, approval_id, "approved", "ou_owner", f"ap-{run_id}")
    result = scheduler.on_approval_resolved(run_id, approval_id, "approved", "ou_owner")
    assert result["status"] == "succeeded"
    assert not temp_path.exists()
    assert "全绿" not in str(transport.sent[-1]["card"])


def test_pool_size_limits_active_slots(tmp_path):
    scheduler, queue, client, store, transport, pending = build(tmp_path, pool_size=2)
    for index in range(5):
        queue.submit(from_text(f"修复登录页 {index}", source="verify"))
    assert scheduler.run_until_idle() == 5
    assert len(list((tmp_path / "queue" / "done").glob("*.json"))) == 5


def test_replay_dead_dispatch(tmp_path):
    scheduler, queue, client, store, transport, pending = build(tmp_path)
    dispatch = from_text("修复登录页", source="verify")
    queue.submit(dispatch)
    queue.claim_next(0)
    queue.mark_dead(dispatch.dispatch_id, "boom")
    result = scheduler.replay_dead(dispatch.dispatch_id)
    assert result["_queue"]["status"] == "queued"
    scheduler.tick()
    assert queue.find(dispatch.dispatch_id)["_queue"]["status"] == "done"


def test_metrics_reject_rate(tmp_path):
    scheduler, queue, client, store, transport, pending = build(tmp_path)
    dispatch = from_text("删掉旧日志", source="verify")
    queue.submit(dispatch)
    scheduler.tick()
    payload = queue.find(dispatch.dispatch_id)
    run_id = payload["_queue"]["run_id"]
    approval_id = payload["_queue"]["approval_id"]
    client.resolve_approval(run_id, approval_id, "denied", "ou", f"x-{run_id}")
    scheduler.on_approval_resolved(run_id, approval_id, "denied", "ou")
    metrics = store.metrics()
    assert metrics["runs"] == 1
    assert metrics["rejected_runs"] == 0
    assert metrics["reject_rate"] == 0.0


def test_unknown_run_approval_returns_not_continued(tmp_path):
    scheduler, _, _, _, _, _ = build(tmp_path)
    assert scheduler.on_approval_resolved("run-nope", "apv", "approved", "ou")["continued"] is False


def test_approval_resume_survives_pending_store_restart(tmp_path):
    scheduler, queue, client, store, transport, pending = build(tmp_path)
    dispatch = from_text("删掉旧日志", source="verify")
    queue.submit(dispatch)
    scheduler.tick()
    payload = queue.find(dispatch.dispatch_id)
    run_id = payload["_queue"]["run_id"]
    approval_id = payload["_queue"]["approval_id"]
    client.resolve_approval(run_id, approval_id, "approved", "ou_owner", f"ap-{run_id}")

    pending.close()
    reopened = PendingStore(tmp_path / "scheduler.db")
    restarted = Scheduler(queue, client, GovernanceGate(store), scheduler.outbox,
                          store, pool_size=2, pending_store=reopened, run_agent=False)
    result = restarted.on_approval_resolved(run_id, approval_id, "approved", "ou_owner")
    assert result["status"] == "succeeded"
    assert queue.find(dispatch.dispatch_id)["_queue"]["status"] == "done"
    second = restarted.on_approval_resolved(run_id, approval_id, "approved", "ou_owner")
    assert second["continued"] is False
    assert second["reason"] == "no_pending_run"
    reopened.close()
    scheduler, queue, client, store, transport, pending = build(tmp_path)
    dispatch = from_text("修复登录页", source="verify")
    queue.submit(dispatch)
    queue.claim_next(0)
    run = client.create_run("key-recover", dispatch.dispatch_id, dispatch.assignee, 2, 500000)
    client.start_run(run["run_id"], "start-recover")
    queue.update_run_id(dispatch.dispatch_id, run["run_id"])

    result = scheduler.recover_interrupted()
    assert result["count"] == 1
    assert result["recovered"][0]["result"] == "dead_interrupted"
    assert queue.find(dispatch.dispatch_id)["_queue"]["status"] == "dead"
    assert client.get_run(run["run_id"])["status"] == "running"


def test_failure_closes_m1_run_and_marks_dead(tmp_path, monkeypatch):
    scheduler, queue, client, store, transport, pending = build(tmp_path)

    def boom(context, cursor):
        raise RuntimeError("scenario exploded")

    monkeypatch.setattr(scheduler, "_advance", boom)
    dispatch = from_text("修复登录页", source="verify")
    queue.submit(dispatch)
    scheduler.tick()
    payload = queue.find(dispatch.dispatch_id)
    assert payload["_queue"]["status"] == "dead"
    assert client.get_run(payload["_queue"]["run_id"])["status"] == "failed"


def test_recover_terminal_running_marks_done(tmp_path):
    scheduler, queue, client, store, transport, pending = build(tmp_path)
    dispatch = from_text("修复登录页", source="verify")
    queue.submit(dispatch)
    queue.claim_next(0)
    run = client.create_run("key-recover-2", dispatch.dispatch_id, dispatch.assignee, 2, 500000)
    client.start_run(run["run_id"], "start-recover-2")
    client.finish_run(run["run_id"], "finish-recover-2", "succeeded", 0, [])
    queue.update_run_id(dispatch.dispatch_id, run["run_id"])

    result = scheduler.recover_interrupted()
    assert result["recovered"][0]["result"] == "done"
    assert queue.find(dispatch.dispatch_id)["_queue"]["status"] == "done"


def test_halt_stops_claiming_and_resume_restores(tmp_path):
    scheduler, queue, client, store, transport, pending = build(tmp_path)
    dispatch = from_text("修复登录页", source="verify")
    queue.submit(dispatch)

    client.halt("ou_owner_01", "drill")
    assert scheduler.tick() == 0
    assert queue.find(dispatch.dispatch_id)["_queue"]["status"] not in ("done", "dead")

    client.resume("ou_owner_01")
    assert scheduler.tick() == 1
    assert queue.find(dispatch.dispatch_id)["_queue"]["status"] == "done"