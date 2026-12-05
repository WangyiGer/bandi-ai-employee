from __future__ import annotations

import json
import threading
import time
import urllib.request

from bandi.local_web import LocalTaskService, make_server


def fake_runner(**kwargs):
    return {"status": "succeeded", "content": f"done: {kwargs['task']}",
            "attempts": [], "usage": {}}


def wait_done(service, task_id, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        task = service.get(task_id)
        if task["status"] not in ("queued", "running"):
            return task
        time.sleep(0.01)
    raise AssertionError("task did not finish")


def test_service_submit_and_get():
    service = LocalTaskService(runner=fake_runner)
    record = service.submit("读 README", write=False)
    assert record["status"] in ("queued", "running", "succeeded")
    done = wait_done(service, record["id"])
    assert done["status"] == "succeeded"
    assert done["result"]["content"] == "done: 读 README"
    assert service.list()[0]["id"] == record["id"]


def test_service_rejects_empty_task():
    service = LocalTaskService(runner=fake_runner)
    try:
        service.submit("  ")
    except ValueError as exc:
        assert "required" in str(exc)
    else:
        raise AssertionError("empty task was accepted")


def test_http_health_and_submit():
    service = LocalTaskService(runner=fake_runner)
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
