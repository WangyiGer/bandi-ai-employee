from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import urllib.error
import urllib.request

import pytest

from bandi import config
from bandi import local_web
from bandi.local_web import LocalTaskService, TaskStore, make_server
from bandi.errors import ConflictError, TaskStateError
from bandi.trace import TraceRecorder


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
        self.calls.append((run_id, approval_id, decision, operator, key))
        return {"run_status": "running"}


class CancelClient(FakeClient):
    def __init__(self):
        super().__init__()
        self.cancel_calls = []

    def cancel_run(self, run_id, idempotency_key, reason="manual_cancel"):
        self.cancel_calls.append((run_id, idempotency_key, reason))
        return {"run_id": run_id, "status": "cancelled", "released_micro_usd": 0}


class ExpiredClient(FakeClient):
    def resolve_approval(self, run_id, approval_id, decision, operator, key):
        raise ConflictError("approval expired before a decision", status=409,
                            code="approval_expired")


class TerminalCancelClient(CancelClient):
    def cancel_run(self, run_id, idempotency_key, reason="manual_cancel"):
        raise ConflictError("run is already terminal", status=409, code="already_terminal")

    def get_run(self, run_id):
        return {"run_id": run_id, "status": "outcome_unknown"}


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


def fake_reviewer(*, root, run_tests, cancel_event=None):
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


def test_health_reports_feishu_heartbeat(tmp_path, monkeypatch):
    heartbeat = tmp_path / "service.heartbeat"
    monkeypatch.setattr(config, "FEISHU_HEARTBEAT", heartbeat)
    service = LocalTaskService(runner=fake_runner, db_path=tmp_path / "tasks.db")
    try:
        missing = service._feishu_status()
        assert missing["feishu_ready"] is False
        assert missing["feishu_age_seconds"] is None

        heartbeat.write_text('{"pid": 1, "ts": 0}', encoding="utf-8")
        fresh = service._feishu_status()
        assert fresh["feishu_ready"] is True
        assert fresh["feishu_age_seconds"] is not None

        old = time.time() - 60
        os.utime(heartbeat, (old, old))
        stale = service._feishu_status()
        assert stale["feishu_ready"] is False
        assert stale["feishu_age_seconds"] >= 30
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


class ReadyProbeProvider:
    def probe(self, timeout):
        return True, ""


def test_ready_reports_model_dependency(tmp_path):
    service = LocalTaskService(
        runner=fake_runner, db_path=tmp_path / "tasks.db",
        provider=ReadyProbeProvider(), provider_name="openai",
    )
    try:
        ready = service.ready()
        assert ready["ready"] is True
        assert ready["status"] == "ready"
        assert ready["checks"] == {"model": True, "m1": True, "halted": True}
        assert ready["reasons"] == []
    finally:
        service.close()


def test_http_ready_returns_503_when_model_down(tmp_path):
    service = LocalTaskService(
        runner=fake_runner, db_path=tmp_path / "tasks.db",
        base_url="http://127.0.0.1:1/v1",
    )
    server = make_server(0, service)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ready", timeout=3)
        assert error.value.code == 503
        payload = json.loads(error.value.read())
        assert payload["ready"] is False
        assert payload["status"] == "not_ready"
        assert "model" in payload["reasons"]
    finally:
        server.shutdown()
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


def test_http_progress_snapshot(tmp_path):
    service = LocalTaskService(runner=fake_runner, db_path=tmp_path / "tasks.db")
    server = make_server(0, service)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/progress", timeout=10) as response:
            payload = json.loads(response.read())
        assert payload["head"]
        assert payload["stage"]["id"] == "M4"
        assert len(payload["milestones"]) == 6
        assert len(payload["modules"]) >= 4
        assert any(item["label"] == "Python" for item in payload["checks"])
        assert payload["production_release"] is False
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=3) as response:
            assert "简洁工作台" in response.read().decode("utf-8")
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/advanced.html", timeout=3) as response:
            assert "本地控制台" in response.read().decode("utf-8")
    finally:
        server.shutdown()
        server.server_close()
        service.close()


def test_patch_preview_is_scoped_to_selfdev_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(local_web.config, "VAR", tmp_path / "var")
    run_dir = tmp_path / "var" / "selfdev" / "runs" / "sd-test"
    run_dir.mkdir(parents=True)
    patch = run_dir / "changes.patch"
    patch.write_text("diff --git a/x b/x\n+hello\n", encoding="utf-8")
    preview = local_web._patch_preview({"result": {"patch_path": str(patch)}})
    assert preview["available"] is True
    assert preview["text"].startswith("diff --git")
    outside = tmp_path / "outside.patch"
    outside.write_text("not allowed", encoding="utf-8")
    assert local_web._patch_preview({"result": {"patch_path": str(outside)}})["available"] is False


def test_http_rejects_cross_origin_post(tmp_path):
    service = LocalTaskService(runner=fake_runner, db_path=tmp_path / "tasks.db")
    server = make_server(0, service)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    payload = json.dumps({"task": "csrf attempt", "write": False}).encode("utf-8")
    try:
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/tasks", data=payload,
            headers={"Content-Type": "text/plain", "Origin": "http://evil.example"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=3)
        assert caught.value.code == 403
        assert json.loads(caught.value.read())["error"] == "forbidden_origin"
        assert service.list() == []

        allowed = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/tasks", data=payload,
            headers={"Content-Type": "application/json",
                     "Origin": f"http://127.0.0.1:{port}"},
            method="POST",
        )
        with urllib.request.urlopen(allowed, timeout=3) as response:
            assert response.status == 202
    finally:
        server.shutdown()
        server.server_close()
        service.close()


def test_http_approval_binds_run_and_approval_ids(tmp_path):
    client = FakeClient()
    service = LocalTaskService(runner=fake_waiting, resumer=fake_resume,
                               db_path=tmp_path / "tasks.db", client=client)
    server = make_server(0, service)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def post(payload):
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/tasks/{record['id']}/approve",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=3) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    try:
        record = service.submit("删旧日志", write=True, dangerous=True)
        assert wait_done(service, record["id"])["status"] == "waiting_approval"

        status, body = post({
            "decision": "approved", "run_id": "run-stale", "approval_id": "apv-1",
        })
        assert status == 400
        assert "does not match" in body["error"]
        assert client.calls == []

        status, body = post({
            "decision": "approved", "run_id": "run-wait", "approval_id": "apv-1",
        })
        assert status == 200
        assert body["status"] in ("running", "succeeded")
        assert client.calls[0][:4] == (
            "run-wait", "apv-1", "approved", "local-ui",
        )
        assert wait_done(service, record["id"])["status"] == "succeeded"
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
        assert client.calls[0][4] == f"local-approval-{record['id']}-apv-1-approved"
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


def test_cancel_waiting_task_is_rejected_while_approval_is_inflight(tmp_path):
    client = SlowApproveClient()
    service = LocalTaskService(runner=fake_waiting, resumer=fake_resume,
                               db_path=tmp_path / "tasks.db", client=client)
    outcome = {}
    worker = threading.Thread(target=lambda: outcome.update(
        service.approve(record["id"], "approved")))
    started = False
    try:
        record = service.submit("删旧日志", write=True, dangerous=True)
        wait_done(service, record["id"])
        worker.start()
        started = True
        assert client.entered.wait(1)
        with pytest.raises(TaskStateError, match="approval is being processed"):
            service.cancel(record["id"])
    finally:
        client.release.set()
        if started:
            worker.join(2)
        service.close()


def test_cancel_queued_task_never_runs(tmp_path):
    entered = threading.Event()
    release = threading.Event()
    ran = []

    def blocking_runner(**kwargs):
        ran.append(kwargs["task"])
        entered.set()
        release.wait(3)
        return fake_runner(**kwargs)

    service = LocalTaskService(runner=blocking_runner, max_workers=1,
                               db_path=tmp_path / "tasks.db")
    try:
        first = service.submit("先占住 worker")
        assert entered.wait(1)
        second = service.submit("这个任务应被取消")
        cancelled = service.cancel(second["id"])
        assert cancelled["status"] == "cancelled"
        assert "未开始执行" in cancelled["error"]
        assert ran == ["先占住 worker"]

        release.set()
        assert wait_done(service, first["id"])["status"] == "succeeded"
        assert wait_done(service, second["id"])["status"] == "cancelled"
    finally:
        release.set()
        service.close()


def test_cancel_waiting_approval_releases_m1_and_marks_cancelled(tmp_path):
    client = CancelClient()
    service = LocalTaskService(runner=fake_waiting, db_path=tmp_path / "tasks.db",
                               client=client)
    try:
        record = service.submit("删旧日志", write=True, dangerous=True)
        assert wait_done(service, record["id"])["status"] == "waiting_approval"
        cancelled = service.cancel(record["id"], reason="不需要了")
        assert cancelled["status"] == "cancelled"
        assert cancelled["error"] == "已取消：不需要了"
        assert cancelled["result"]["cancel"]["reason"] == "不需要了"
        assert client.cancel_calls[0][0] == "run-wait"
        assert client.cancel_calls[0][2] == "不需要了"
    finally:
        service.close()


def test_cancel_already_terminal_reconciles_local_state(tmp_path):
    client = TerminalCancelClient()
    service = LocalTaskService(runner=fake_waiting, db_path=tmp_path / "tasks.db",
                               client=client)
    try:
        record = service.submit("删旧日志", write=True, dangerous=True)
        assert wait_done(service, record["id"])["status"] == "waiting_approval"
        cancelled = service.cancel(record["id"])
        assert cancelled["status"] == "outcome_unknown"
        assert "对账" in (cancelled.get("error") or "")
    finally:
        service.close()


def test_cancel_running_task_signals_worker_and_cancels_m1(tmp_path):
    entered = threading.Event()
    release = threading.Event()
    client = CancelClient()

    def blocking_runner(**kwargs):
        kwargs["on_run"]("run-running")
        entered.set()
        assert kwargs["cancel_event"].wait(2)
        release.wait(3)
        return {"status": "cancelled", "run_id": "run-running",
                "error": "cancelled", "attempts": [], "usage": {}}

    service = LocalTaskService(runner=blocking_runner, max_workers=1,
                               db_path=tmp_path / "tasks.db", client=client)
    try:
        record = service.submit("运行中取消")
        assert entered.wait(1)
        cancelled = service.cancel(record["id"])
        assert cancelled["status"] == "cancelled"
        assert "运行中" in cancelled["error"]
        assert client.cancel_calls[0][0] == "run-running"
    finally:
        release.set()
        service.close()


class OutcomeUnknownCancelClient(CancelClient):
    def cancel_run(self, run_id, idempotency_key, reason="manual_cancel"):
        self.cancel_calls.append((run_id, idempotency_key, reason))
        return {"run_id": run_id, "status": "outcome_unknown",
                "reason": "unacked_attempts", "released_micro_usd": 0}


def test_cancel_running_with_issued_attempt_keeps_outcome_unknown(tmp_path):
    entered = threading.Event()
    release = threading.Event()
    client = OutcomeUnknownCancelClient()

    def blocking_runner(**kwargs):
        kwargs["on_run"]("run-unknown-running")
        entered.set()
        assert kwargs["cancel_event"].wait(2)
        release.wait(3)
        return {"status": "cancelled", "run_id": "run-unknown-running",
                "error": "cancelled", "attempts": [], "usage": {}}

    service = LocalTaskService(runner=blocking_runner, max_workers=1,
                               db_path=tmp_path / "tasks.db", client=client)
    try:
        record = service.submit("运行中取消但有工具在飞")
        assert entered.wait(1)
        cancelled = service.cancel(record["id"])
        assert cancelled["status"] == "outcome_unknown"
        assert "结果未知" in cancelled["error"]
        release.set()
        deadline = time.time() + 3
        while service._workers and time.time() < deadline:
            time.sleep(0.01)
        kept = service.get(record["id"])
        assert kept["status"] == "outcome_unknown"
        assert "结果未知" in kept["error"]
    finally:
        release.set()
        service.close()


def test_retry_failed_task_clones_params_and_context(tmp_path):
    calls = []

    def flaky_runner(**kwargs):
        calls.append(kwargs["task"])
        if len(calls) == 1:
            return {"status": "failed", "error": "boom", "run_id": "run-fail"}
        return fake_runner(**kwargs)

    service = LocalTaskService(runner=flaky_runner, db_path=tmp_path / "tasks.db")
    try:
        record = service.submit(
            "重试我", write=True, context={"channel": "feishu", "chat_id": "oc_1"})
        failed = wait_done(service, record["id"])
        assert failed["status"] == "failed"

        retry = service.retry(record["id"])
        assert retry["id"] != record["id"]
        assert retry["task"] == "重试我"
        assert retry["write"] is True
        assert retry["context"]["retry_of"] == record["id"]
        assert retry["context"]["channel"] == "feishu"

        done = wait_done(service, retry["id"])
        assert done["status"] == "succeeded"
        assert len(calls) == 2
    finally:
        service.close()


def test_retry_outcome_unknown_requires_manual_review(tmp_path):
    def unknown_runner(**kwargs):
        return {"status": "outcome_unknown", "run_id": "run-unknown"}

    service = LocalTaskService(runner=unknown_runner, db_path=tmp_path / "tasks.db")
    try:
        record = service.submit("结果未知")
        assert wait_done(service, record["id"])["status"] == "outcome_unknown"
        with pytest.raises(TaskStateError, match="manual review"):
            service.retry(record["id"])
    finally:
        service.close()


def test_retry_rejects_unfinished_task(tmp_path):
    entered = threading.Event()
    release = threading.Event()

    def blocking_runner(**kwargs):
        entered.set()
        release.wait(3)
        return fake_runner(**kwargs)

    service = LocalTaskService(runner=blocking_runner, max_workers=1,
                               db_path=tmp_path / "tasks.db")
    try:
        record = service.submit("还没结束")
        assert entered.wait(1)
        with pytest.raises(TaskStateError, match="finished"):
            service.retry(record["id"])
    finally:
        release.set()
        service.close()


def test_http_cancel_waiting_task(tmp_path):
    client = CancelClient()
    service = LocalTaskService(runner=fake_waiting, db_path=tmp_path / "tasks.db",
                               client=client)
    server = make_server(0, service)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def post(task_id, action, payload=None):
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/tasks/{task_id}/{action}",
            data=json.dumps(payload or {}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=3) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    try:
        record = service.submit("删旧日志", write=True, dangerous=True)
        assert wait_done(service, record["id"])["status"] == "waiting_approval"
        status, body = post(record["id"], "cancel")
        assert status == 200
        assert body["status"] == "cancelled"
    finally:
        server.shutdown()
        server.server_close()
        service.close()


def test_http_retry_returns_new_task(tmp_path):
    calls = []

    def flaky_runner(**kwargs):
        calls.append(kwargs["task"])
        if len(calls) == 1:
            return {"status": "failed", "error": "boom"}
        return fake_runner(**kwargs)

    service = LocalTaskService(runner=flaky_runner, db_path=tmp_path / "tasks.db")
    server = make_server(0, service)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/tasks",
            data=json.dumps({"task": "重试路由"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=3) as response:
            record = json.loads(response.read())
        assert wait_done(service, record["id"])["status"] == "failed"

        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/tasks/{record['id']}/retry",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=3) as response:
            assert response.status == 202
            retried = json.loads(response.read())
        assert retried["id"] != record["id"]
        assert wait_done(service, retried["id"])["status"] == "succeeded"
    finally:
        server.shutdown()
        server.server_close()
        service.close()


def test_http_cancel_running_task_returns_200(tmp_path):
    entered = threading.Event()
    release = threading.Event()
    client = CancelClient()

    def blocking_runner(**kwargs):
        kwargs["on_run"]("run-http-running")
        entered.set()
        assert kwargs["cancel_event"].wait(2)
        release.wait(3)
        return {"status": "cancelled", "run_id": "run-http-running",
                "error": "cancelled", "attempts": [], "usage": {}}

    service = LocalTaskService(runner=blocking_runner, max_workers=1,
                               db_path=tmp_path / "tasks.db", client=client)
    server = make_server(0, service)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        record = service.submit("运行中")
        assert entered.wait(1)
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/tasks/{record['id']}/cancel",
            data=b"{}", headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(request, timeout=3) as response:
            assert response.status == 200
            body = json.loads(response.read())
        assert body["status"] == "cancelled"
    finally:
        release.set()
        server.shutdown()
        server.server_close()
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


def test_update_listener_runs_after_commit_and_before_worker(tmp_path):
    updates = []
    started = []

    def listener(record):
        updates.append((record["status"], list(started)))
        if record["status"] == "queued":
            raise RuntimeError("notification unavailable")

    def runner(**kwargs):
        started.append(True)
        return fake_runner(**kwargs)

    service = LocalTaskService(runner=runner, db_path=tmp_path / "tasks.db",
                               on_update=listener)
    try:
        record = service.submit("通知顺序", context={"channel": "feishu", "chat_id": "oc_1"})
        done = wait_done(service, record["id"])
        deadline = time.time() + 2
        while updates[-1][0] != "succeeded" and time.time() < deadline:
            time.sleep(0.01)
        assert updates[0] == ("queued", [])
        assert updates[-1][0] == "succeeded"
        assert done["context"] == {"channel": "feishu", "chat_id": "oc_1"}
    finally:
        service.close()


def test_task_store_migrates_context_for_existing_database(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute(
        """CREATE TABLE tasks (
            id TEXT PRIMARY KEY, task TEXT NOT NULL,
            mode TEXT NOT NULL DEFAULT 'task', write INTEGER NOT NULL DEFAULT 0,
            dangerous INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL,
            created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
            run_id TEXT, result_json TEXT, error TEXT
        )"""
    )
    conn.execute(
        "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("task-old", "旧任务", "task", 0, 0, "succeeded", "2026-12-07",
         None, None, "run-old", None, None),
    )
    conn.commit()
    conn.close()

    store = TaskStore(path)
    try:
        restored = store.get("task-old")
        assert restored["context"] == {}
        assert restored["status"] == "succeeded"
    finally:
        store.close()


def test_approval_expected_ids_reject_stale_card(tmp_path):
    client = FakeClient()
    service = LocalTaskService(runner=fake_waiting, resumer=fake_resume,
                               db_path=tmp_path / "tasks.db", client=client)
    try:
        record = service.submit("删旧日志", dangerous=True)
        wait_done(service, record["id"])
        try:
            service.approve(record["id"], "approved", expected_run_id="run-wait",
                            expected_approval_id="apv-old")
        except ValueError as exc:
            assert "does not match" in str(exc)
        else:
            raise AssertionError("stale approval was accepted")
        assert client.calls == []
        assert service.get(record["id"])["status"] == "waiting_approval"
    finally:
        service.close()


def test_task_query_paginates_filters_and_validates(tmp_path):
    path = tmp_path / "tasks.db"
    store = TaskStore(path)
    for index in range(25):
        record = _interrupted_record(f"task-{index:02d}")
        record["task"] = f"任务 {index:02d}"
        record["status"] = "succeeded" if index % 2 == 0 else "failed"
        record["created_at"] = f"2026-12-07T00:00:{index:02d}+08:00"
        store.create(record)
    store.close()

    service = LocalTaskService(runner=fake_runner, db_path=path)
    try:
        first = service.query_tasks(page=1, page_size=10)
        assert first["total"] == 25
        assert first["pages"] == 3
        assert [item["id"] for item in first["tasks"]] == [
            f"task-{index:02d}" for index in range(24, 14, -1)
        ]
        third = service.query_tasks(page=3, page_size=10)
        assert len(third["tasks"]) == 5
        assert third["tasks"][-1]["id"] == "task-00"

        failed = service.query_tasks(page=1, page_size=10, status="failed")
        assert failed["total"] == 12
        assert failed["pages"] == 2
        assert all(item["status"] == "failed" for item in failed["tasks"])
        second = service.query_tasks(page=2, page_size=10, status="failed")
        assert [item["id"] for item in second["tasks"]] == ["task-03", "task-01"]

        for kwargs in ({"page": 0}, {"page_size": 0}, {"page_size": 101},
                       {"status": "not_a_status"}):
            try:
                service.query_tasks(**kwargs)
            except ValueError:
                pass
            else:
                raise AssertionError(f"invalid query accepted: {kwargs}")
    finally:
        service.close()


def test_http_task_list_supports_pagination_and_filters(tmp_path):
    service = LocalTaskService(runner=fake_runner, db_path=tmp_path / "tasks.db")
    first = service.submit("第一条")
    wait_done(service, first["id"])
    second = service.submit("第二条")
    wait_done(service, second["id"])
    server = make_server(0, service)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def get(path):
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=3) as response:
            return json.loads(response.read())

    try:
        page1 = get("/api/tasks?page=1&page_size=1&status=succeeded")
        page2 = get("/api/tasks?page=2&page_size=1&status=succeeded")
        assert page1["total"] == page2["total"] == 2
        assert page1["pages"] == page2["pages"] == 2
        assert len(page1["tasks"]) == len(page2["tasks"]) == 1
        assert page1["tasks"][0]["id"] != page2["tasks"][0]["id"]
        empty = get("/api/tasks?status=failed")
        assert empty["total"] == 0
        assert empty["tasks"] == []
        try:
            get("/api/tasks?page_size=101")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
        else:
            raise AssertionError("invalid page_size was accepted")
    finally:
        server.shutdown()
        server.server_close()
        service.close()


def test_http_recovery_scans_active_tasks_beyond_first_page(tmp_path):
    path = tmp_path / "tasks.db"
    store = TaskStore(path)
    for index in range(30):
        record = _interrupted_record(f"task-recover-{index:02d}")
        record["status"] = "running" if index < 25 else "succeeded"
        record["created_at"] = f"2026-12-07T00:00:{index:02d}+08:00"
        store.create(record)
    store.close()

    client = RecoveryClient("running")
    service = LocalTaskService(runner=fake_runner, db_path=path,
                               m1_mode="http", client=client)
    try:
        assert service.recovery["count"] == 25
        records = service.list()
        assert sum(item["status"] == "failed" for item in records) == 25
        assert sum(item["status"] == "succeeded" for item in records) == 5
        page = service.query_tasks(page=2, page_size=20)
        assert page["total"] == 30
        assert len(page["tasks"]) == 10
    finally:
        service.close()


def test_close_waits_for_result_listener(tmp_path):
    entered = threading.Event()
    release = threading.Event()

    def listener(record):
        if record["status"] == "succeeded":
            entered.set()
            release.wait(3)

    service = LocalTaskService(runner=fake_runner, db_path=tmp_path / "tasks.db",
                               on_update=listener)
    closer = None
    try:
        record = service.submit("等待通知完成")
        assert entered.wait(2)
        closer = threading.Thread(target=service.close)
        closer.start()
        time.sleep(0.05)
        assert closer.is_alive()
        release.set()
        closer.join(2)
        assert not closer.is_alive()
        try:
            service.submit("关闭后任务")
        except ValueError as exc:
            assert "closed" in str(exc)
        else:
            raise AssertionError("closed service accepted a task")
    finally:
        release.set()
        if closer is not None:
            closer.join(2)
        else:
            service.close()


def test_session_heartbeat_is_tracked(tmp_path):
    service = LocalTaskService(runner=fake_runner, db_path=tmp_path / "tasks.db")
    server = make_server(0, service)
    monitor = local_web.SessionMonitor(server, 60)
    server.RequestHandlerClass.session_monitor = monitor
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/session/ping", timeout=3) as response:
            payload = json.loads(response.read())
        assert payload == {"ok": True}
        assert monitor.last_seen is not None
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/session/leave",
            data=b"{}", method="POST", headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=3) as response:
            assert json.loads(response.read()) == {"ok": True}
        assert monitor.left_at is not None
    finally:
        server.shutdown()
        server.server_close()
        service.close()


def test_session_monitor_expires_without_heartbeat():
    closed = threading.Event()

    class FakeServer:
        def shutdown(self):
            closed.set()

    monitor = local_web.SessionMonitor(FakeServer(), 1)
    monitor.ping()
    monitor.start()
    try:
        assert closed.wait(2)
        assert monitor.expired is True
    finally:
        monitor.stop()


def test_session_monitor_pagehide_uses_short_grace():
    closed = threading.Event()

    class FakeServer:
        def shutdown(self):
            closed.set()

    monitor = local_web.SessionMonitor(FakeServer(), 60, leave_grace=1)
    monitor.ping()
    monitor.leave()
    monitor.start()
    try:
        assert closed.wait(2)
        assert monitor.expired is True
    finally:
        monitor.stop()


def test_stop_process_does_not_decode_localized_taskkill(monkeypatch):
    calls = {}

    def fake_run(*args, **kwargs):
        calls["args"] = args
        calls["kwargs"] = kwargs

    monkeypatch.setattr(local_web.os, "name", "nt")
    monkeypatch.setattr(local_web.subprocess, "run", fake_run)

    local_web.stop_process(4321)

    assert calls["args"][0] == ["taskkill", "/F", "/T", "/PID", "4321"]
    assert "text" not in calls["kwargs"]
    assert "capture_output" not in calls["kwargs"]
    assert calls["kwargs"]["stdout"] is local_web.subprocess.DEVNULL
    assert calls["kwargs"]["stderr"] is local_web.subprocess.DEVNULL


def test_http_halt_and_resume_gate_submission(tmp_path):
    service = LocalTaskService(runner=fake_runner, db_path=tmp_path / "tasks.db")
    server = make_server(0, service)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        def post(path, payload):
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(request, timeout=3) as response:
                    return response.status, json.loads(response.read())
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read())

        status, payload = post("/api/halt", {"operator": "ou_owner_01", "reason": "drill"})
        assert status == 200 and payload["state"]["halted"] is True
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3) as response:
            assert json.loads(response.read())["halted"] is True
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/halt", timeout=3) as response:
            assert json.loads(response.read())["halted"] is True

        status, payload = post("/api/tasks", {"task": "halted work"})
        assert status == 409 and "halted" in payload["error"]

        status, _ = post("/api/resume", {"operator": "ou_owner_01"})
        assert status == 200
        status, payload = post("/api/tasks", {"task": "after resume"})
        assert status == 202
        wait_done(service, payload["id"])
    finally:
        server.shutdown()
        server.server_close()
        service.close()


def test_http_task_trace_returns_recorded_spans(tmp_path, monkeypatch):
    trace_dir = tmp_path / "traces"
    monkeypatch.setenv("BANDI_TRACE_DIR", str(trace_dir))
    service = LocalTaskService(runner=fake_runner, db_path=tmp_path / "tasks.db")
    record = service.submit("看 trace")
    wait_done(service, record["id"])
    recorder = TraceRecorder("run-fake", directory=trace_dir)
    with recorder.span("invoke_agent", "invoke_agent") as root:
        with recorder.span("chat", "chat", parent_span_id=root["span_id"]) as span:
            span["gen_ai.usage.input_tokens"] = 5

    server = make_server(0, service)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/tasks/{record['id']}/trace", timeout=3) as response:
            payload = json.loads(response.read())
        assert payload["run_id"] == "run-fake"
        assert payload["count"] == 2
        assert [item["name"] for item in payload["events"]] == ["invoke_agent", "chat"]
    finally:
        server.shutdown()
        server.server_close()
        service.close()