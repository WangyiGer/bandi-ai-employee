from __future__ import annotations

import pytest

from bandi.dispatch.models import from_text
from bandi.dispatch.queue import FileDispatchQueue
from bandi.errors import LocalInputError


def test_submit_and_position(tmp_path):
    queue = FileDispatchQueue(tmp_path)
    first = from_text("低优先级任务", priority=7)
    second = from_text("高优先级任务", priority=2)
    queue.submit(first)
    queue.submit(second)
    assert queue.position(second.dispatch_id) == 1
    assert queue.position(first.dispatch_id) == 2


def test_claim_next_respects_priority(tmp_path):
    queue = FileDispatchQueue(tmp_path)
    low = from_text("低优先级", priority=7)
    high = from_text("高优先级", priority=1)
    queue.submit(low)
    queue.submit(high)
    claimed = queue.claim_next(slot=0)
    assert claimed is not None
    assert claimed.dispatch_id == high.dispatch_id
    assert queue.count_running() == 1


def test_duplicate_submit_is_noop(tmp_path):
    queue = FileDispatchQueue(tmp_path)
    dispatch = from_text("修复登录页")
    first = queue.submit(dispatch)
    second = queue.submit(dispatch)
    assert first["dispatch"]["dispatch_id"] == second["dispatch"]["dispatch_id"]
    assert len(queue.list_pending()) == 1


def test_mark_done_moves_file(tmp_path):
    queue = FileDispatchQueue(tmp_path)
    dispatch = from_text("修复登录页")
    queue.submit(dispatch)
    queue.claim_next(0)
    queue.mark_done(dispatch.dispatch_id, "run-1")
    assert queue.find(dispatch.dispatch_id)["_queue"]["status"] == "done"
    assert (tmp_path / "done" / f"{dispatch.dispatch_id}.json").exists()


def test_mark_dead_and_replay(tmp_path):
    queue = FileDispatchQueue(tmp_path)
    dispatch = from_text("修复登录页")
    queue.submit(dispatch)
    queue.claim_next(0)
    queue.mark_dead(dispatch.dispatch_id, "boom")
    payload = queue.find(dispatch.dispatch_id)
    assert payload["_queue"]["retry_count"] == 1
    queue.replay(dispatch.dispatch_id)
    assert queue.find(dispatch.dispatch_id)["_queue"]["status"] == "queued"
    assert queue.position(dispatch.dispatch_id) == 1


def test_mark_waiting_and_release(tmp_path):
    queue = FileDispatchQueue(tmp_path)
    dispatch = from_text("删掉旧日志")
    queue.submit(dispatch)
    queue.claim_next(0)
    queue.mark_waiting(dispatch.dispatch_id, "run-1", "apv-1")
    assert queue.find(dispatch.dispatch_id)["_queue"]["status"] == "awaiting_approval"
    queue.release(dispatch.dispatch_id)
    assert queue.find(dispatch.dispatch_id)["_queue"]["status"] == "queued"


def test_invalid_transition_raises(tmp_path):
    queue = FileDispatchQueue(tmp_path)
    dispatch = from_text("修复登录页")
    queue.submit(dispatch)
    with pytest.raises(LocalInputError):
        queue.mark_done(dispatch.dispatch_id, "run-1")


def test_no_tmp_files_left(tmp_path):
    queue = FileDispatchQueue(tmp_path)
    queue.submit(from_text("修复登录页"))
    assert not list(tmp_path.rglob("*.tmp"))
