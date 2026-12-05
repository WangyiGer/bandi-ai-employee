from __future__ import annotations

import json
import threading
import time
import urllib.request

from bandi.local_web import LocalTaskService, TaskStore, make_server
from bandi.errors import ConflictError


def fake_runner(**kwargs):
    return {"status": "succeeded", "content": f"done: {kwargs['task']}",
            "attempts": [], "usage": {}, "run_id": "run-fake"}


def fake_waiting(**kwargs):
    return {"status": "waiting_approval", "run_id": "run-wait",
            "result": {"pending": {"approval_id": "apv-1", "tool": "fs.delete"}},
            "pending": {"approval_id": "apv-1", "tool": "fs.delete"}}


def fake_resume(**kwargs):
    return {"status": "succeeded", "content": "approved done", "attempts": [],
            "usage": {}, "run_id": "run-wait"}


class FakeClient:
    def __init__(self):
        self.calls = []

    def resolve_approval(self, run_id, approval_id, decision, operator, key):
        self.calls.append((run_id, approval_id, decision, operator))
        return {"run_status": "running"}


class ExpiredClient(FakeClient):
    def resolve_approval(self, run_id, approval_id, decision, operator, key):
        raise ConflictError("approval expired before a decision", status=409,
                            code="approval_expired")


class SlowApproveClient(FakeClient):
    def __init__(self):
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()

    def resolve_approval(self, run_id, approval_id, decision, operator, key):
        self.entered.set()
        self.release.wait(3)
        return super().resolve_approval(run_id, approval_id, decision, operator, key)


class FakeReport:
    ok = True
    summary = "审查通过：0 条提示，0 组测试失败"

    def to_dict(self):
        return {"ok": True, "summary": self.summary, "findings": [], "tests": [],
                "changed_files": [], "counts": {"error": 0, "warn": 0, "info": 0}}


def fake_reviewer(*, root, run_tests):
    return FakeReport()


def fake_developer(**kwargs):
    if kwargs.get("on_run"):
        kwargs["on_run"]("run-develop")
    return {"status": "succeeded", "mode": "develop", "run_id": "run-develop",
            "worktree": "var/selfdev/worktrees/sd-test",
            "patch_path": "var/selfdev/runs/sd-test/changes.patch",
            "diff_stat": "1 file changed", "changed_files": ["v2/bandi/x.py"],
            "review": {"ok": True, "summary": "审查通过", "findings": [], "tests": []},
            "content": "done", "attempts": [], "usage": {}}


class RecoveryClient(FakeClient):
    def __init__(self, status, finish_status="failed"):
        super().__init__()
        self.status = status
        self.finish_status = finish_status
        self.run_id = None
        self.started = None
        self.finished = None

    def get_run(self, run_id):
        self.run_id = run_id
        return {"run_id": run_id, "status": self.status}

    def start_run(self, run_id, idempotency_key, reserve_micro_usd=None):
        self.started = (run_id, reserve_micro_usd)
        return {"run_id": run_id, "status": "running"}

    def finish_run(self, run_id, idempotency_key, outcome, charge_micro_usd, attempts):
        self.finished = (run_id, outcome, charge_micro_usd, attempts)
        return {"run_id": run_id, "status": self.finish_status}


def wait_done(service, task_id, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        task = service.get(task_id)
        if task["status"] not in ("queued", "running"):
            return task
        time.sleep(0.01)
    raise AssertionError("task did not finish")


def test_service_submit_and_get(tmp_path):
    service = LocalTaskService(runner=fake_runner, db_path=tmp_path / "tasks.db")
    try:
        record = service.submit("读 README", write=False)
        done = wait_done(service, record["id"])
        assert done["status"] == "succeeded"
        assert done["result"]["content"] == "done: 读 README"
        assert service.list()[0]["id"] == record["id"]
    finally:
        service.close()


def test_service_rejects_empty_task(tmp_path):
    service = LocalTaskService(runner=fake_runner, db_path=tmp_path / "tasks.db")
    try:
        service.submit("  ")
    except ValueError as exc:
        assert "required" in str(exc)
    else:
        raise AssertionError("empty task was accepted")
    finally:
        service.close()


def test_health_reports_unreachable_model(tmp_path):
    service = LocalTaskService(runner=fake_runner, db_path=tmp_path / "tasks.db",
                               base_url="http://127.0.0.1:1/v1")
    try:
        health = service.health()
        assert health["status"] == "degraded"
        assert health["model_ready"] is False
        assert "URLError" in health["dependency_error"] or "Connection" in health["dependency_error"]
    finally:
        service.close()


class FailingProbeProvider:
    def probe(self, timeout):
        return False, "model probe HTTP 401: invalid key"


def test_service_default_turn_budget_is_not_six(tmp_path):
    service = LocalTaskService(runner=fake_runner, db_path=tmp_path / "tasks.db")
    try:
        assert service.max_turns == 12
    finally:
        service.close()


def test_health_reports_provider_probe_failure(tmp_path):
    service = LocalTaskService(
        runner=fake_runner, db_path=tmp_path / "tasks.db",
        provider=FailingProbeProvider(), provider_name="openai",
    )
    try:
        health = service.health()
        assert health["status"] == "degraded"
        assert health["model_ready"] is False
        assert health["provider"] == "openai"
        assert "HTTP 401" in health["dependency_error"]
    finally:
        service.close()


def test_review_mode_runs_reviewer_without_write(tmp_path):
    service = LocalTaskService(runner=fake_runner, reviewer=fake_reviewer,
                               db_path=tmp_path / "tasks.db")
    try:
        record = service.submit("审查当前项目", mode="review", write=True, dangerous=True)
        assert record["mode"] == "review"
        assert record["write"] is False
        assert record["dangerous"] is False
        done = wait_done(service, record["id"])
        assert done["status"] == "succeeded"
        assert done["result"]["review"]["ok"] is True
        assert done["run_id"] is None
    finally:
        service.close()


def test_develop_mode_surfaces_result_error_on_task(tmp_path):
    def developer(**kwargs):
        return {
            "status": "degraded", "mode": "develop", "run_id": "run-develop",
            "error": "agent produced no file changes",
            "worktree": "var/selfdev/worktrees/sd-test",
            "patch_path": "var/selfdev/runs/sd-test/changes.patch",
            "diff_stat": "", "changed_files": [],
            "review": {"ok": True, "summary": "审查通过", "findings": [], "tests": []},
            "content": "done", "attempts": [], "usage": {},
        }

    service = LocalTaskService(runner=fake_runner, developer=developer,
                               db_path=tmp_path / "tasks.db")
    try:
        record = service.submit("加一个小功能", mode="develop")
        done = wait_done(service, record["id"])
        assert done["status"] == "degraded"
        assert done["error"] == "agent produced no file changes"
        assert done["result"]["error"] == "agent produced no file changes"
    finally:
        service.close()


def test_develop_mode_uses_isolated_developer(tmp_path):
    seen = {}

    def developer(**kwargs):
        seen.update(kwargs)
        if kwargs.get("on_run"):
            kwargs["on_run"]("run-develop")
        return fake_developer(**kwargs)

    service = LocalTaskService(runner=fake_runner, developer=developer,
                               db_path=tmp_path / "tasks.db")
    try:
        record = service.submit("加一个小功能", mode="develop")
        assert record["mode"] == "develop"
        assert record["write"] is True
        done = wait_done(service, record["id"])
        assert done["status"] == "succeeded"
        assert done["run_id"] == "run-develop"
        assert done["result"]["patch_path"].endswith("changes.patch")
        assert seen["requirement"] == "加一个小功能"
    finally:
        service.close()


def test_http_health_and_submit(tmp_path):
    service = LocalTaskService(runner=fake_runner, db_path=tmp_path / "tasks.db")
    server = make_server(0, service)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3) as response:
            assert json.loads(response.read())["mode"] == "local"
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/tasks",
            data=json.dumps({"task": "hello", "write": False}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=3) as response:
            record = json.loads(response.read())
        assert record["task"] == "hello"
        done = wait_done(service, record["id"])
        assert done["status"] == "succeeded"
    finally:
        server.shutdown()
        server.server_close()
        service.close()


def test_approval_resumes_task(tmp_path):
    client = FakeClient()
    service = LocalTaskService(runner=fake_waiting, resumer=fake_resume,
                               db_path=tmp_path / "tasks.db", client=client)
    try:
        record = service.submit("删旧日志", write=True, dangerous=True)
        waiting = wait_done(service, record["id"])
        assert waiting["status"] == "waiting_approval"
        approved = service.approve(record["id"], "approved")
        assert approved["status"] in ("running", "succeeded")
        done = wait_done(service, record["id"])
        assert done["status"] == "succeeded"
        assert done["result"]["content"] == "approved done"
        assert client.calls[0][2] == "approved"
    finally:
        service.close()


def test_approval_does_not_block_reads_while_m1_is_slow(tmp_path):
    client = SlowApproveClient()
    service = LocalTaskService(runner=fake_waiting, resumer=fake_resume,
                               db_path=tmp_path / "tasks.db", client=client)
    try:
        record = service.submit("删旧日志", write=True, dangerous=True)
        wait_done(service, record["id"])
        outcome = {}
        worker = threading.Thread(target=lambda: outcome.update(
            service.approve(record["id"], "approved")))
        worker.start()
        assert client.entered.wait(1)

        try:
            service.approve(record["id"], "approved")
        except ValueError as exc:
            assert "already being processed" in str(exc)
        else:
            raise AssertionError("duplicate approval was accepted")

        release_timer = threading.Timer(1.0, client.release.set)
        release_timer.start()
        started = time.monotonic()
        try:
            service.list()
            elapsed = time.monotonic() - started
        finally:
            client.release.set()
            release_timer.cancel()
            worker.join(2)
        assert elapsed < 0.5
        assert outcome["status"] in ("running", "succeeded")
        assert wait_done(service, record["id"])["status"] == "succeeded"
    finally:
        service.close()


def test_rejecting_approval_cancels_task(tmp_path):
    client = FakeClient()
    service = LocalTaskService(runner=fake_waiting, resumer=fake_resume,
                               db_path=tmp_path / "tasks.db", client=client)
    try:
        record = service.submit("删旧日志", write=True, dangerous=True)
        wait_done(service, record["id"])
        rejected = service.approve(record["id"], "rejected")
        assert rejected["status"] == "cancelled"
        assert rejected["result"]["status"] == "cancelled"
        assert client.calls[0][2] == "denied"
    finally:
        service.close()


def test_expired_approval_marks_task_cancelled(tmp_path):
    client = ExpiredClient()
    service = LocalTaskService(runner=fake_waiting, resumer=fake_resume,
                               db_path=tmp_path / "tasks.db", client=client)
    try:
        record = service.submit("删旧日志", write=True, dangerous=True)
        wait_done(service, record["id"])
        expired = service.approve(record["id"], "approved")
        assert expired["status"] == "cancelled"
        assert "超时" in (expired.get("error") or "")
        assert expired["result"]["status"] == "cancelled"
    finally:
        service.close()


def test_task_history_survives_restart(tmp_path):
    path = tmp_path / "tasks.db"
    first = LocalTaskService(runner=fake_runner, db_path=path)
    record = first.submit("持久化测试")
    wait_done(first, record["id"])
    first.close()

    second = LocalTaskService(runner=fake_runner, db_path=path)
    try:
        restored = second.get(record["id"])
        assert restored["status"] == "succeeded"
        assert restored["result"]["content"] == "done: 持久化测试"
        assert second.list()[0]["id"] == record["id"]
    finally:
        second.close()


def _interrupted_record(task_id="task-recover"):
    return {
        "id": task_id, "task": "恢复测试", "write": False, "dangerous": True,
        "status": "running", "created_at": "2026-12-05T22:00:00+08:00",
        "started_at": "2026-12-05T22:00:01+08:00", "finished_at": None,
        "run_id": "run-recover", "result": {"pending": {"approval_id": "apv-1"}},
        "error": None,
    }


def test_http_recovery_preserves_waiting_approval(tmp_path):
    path = tmp_path / "tasks.db"
    store = TaskStore(path)
    store.create(_interrupted_record())
    store.close()

    client = RecoveryClient("waiting_approval")
    service = LocalTaskService(runner=fake_runner, db_path=path,
                               m1_mode="http", client=client)
    try:
        restored = service.get("task-recover")
        assert restored["status"] == "waiting_approval"
        assert restored["result"]["pending"]["approval_id"] == "apv-1"
        assert client.run_id == "run-recover"
    finally:
        service.close()


def test_http_recovery_closes_unfinished_run(tmp_path):
    path = tmp_path / "tasks.db"
    store = TaskStore(path)
    store.create(_interrupted_record())
    store.close()

    client = RecoveryClient("running", finish_status="outcome_unknown")
    service = LocalTaskService(runner=fake_runner, db_path=path,
                               m1_mode="http", client=client)
    try:
        restored = service.get("task-recover")
        assert restored["status"] == "outcome_unknown"
        assert "recovered_interrupted_run=outcome_unknown" in restored["error"]
        assert client.finished == ("run-recover", "failed", 0, [])
    finally:
        service.close()


def test_http_recovery_starts_then_closes_created_run(tmp_path):
    path = tmp_path / "tasks.db"
    store = TaskStore(path)
    record = _interrupted_record()
    record["status"] = "running"
    store.create(record)
    store.close()

    client = RecoveryClient("created")
    service = LocalTaskService(runner=fake_runner, db_path=path,
                               m1_mode="http", client=client)
    try:
        restored = service.get("task-recover")
        assert restored["status"] == "failed"
        assert client.started == ("run-recover", 0)
        assert client.finished == ("run-recover", "failed", 0, [])
    finally:
        service.close()


def test_runner_receives_run_created_callback(tmp_path):
    seen = []

    def runner(**kwargs):
        kwargs["on_run"]("run-early")
        return {"status": "succeeded", "run_id": "run-early"}

    service = LocalTaskService(runner=runner, db_path=tmp_path / "tasks.db")
    try:
        record = service.submit("早期 run_id")
        done = wait_done(service, record["id"])
        assert done["run_id"] == "run-early"
        assert done["status"] == "succeeded"
    finally:
        service.close()


def test_develop_receives_configured_provider(tmp_path):
    seen = {}
    provider = object()

    def developer(**kwargs):
        seen["provider"] = kwargs.get("provider")
        seen["max_turns"] = kwargs.get("max_turns")
        return fake_developer(**kwargs)

    service = LocalTaskService(
        developer=developer, provider=provider, provider_name="openai",
        db_path=tmp_path / "tasks.db",
    )
    try:
        record = service.submit("开发一个 provider 测试", mode="develop")
        done = wait_done(service, record["id"])
        assert done["status"] == "succeeded"
        assert seen["provider"] is provider
        assert seen["max_turns"] >= 16
        health = service.health()
        assert health["provider"] == "openai"
        assert health["model_ready"] is True
    finally:
        service.close()
