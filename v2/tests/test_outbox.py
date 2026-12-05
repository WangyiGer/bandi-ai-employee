from __future__ import annotations

from bandi.feishu.outbox import CardOutbox, DeadletterStore
from bandi.feishu.transport import FakeTransport


def card():
    return {"header": {"title": {"content": "x"}}, "elements": []}


def test_send_success(tmp_path):
    transport = FakeTransport()
    store = DeadletterStore(tmp_path / "outbox.db")
    outbox = CardOutbox(transport, store)
    message_id = outbox.send("oc_1", card(), card_type="confirm")
    assert message_id == "om_fake_0001"
    assert store.list() == []


def test_retry_three_times_then_deadletter(tmp_path):
    transport = FakeTransport(fail_times=10)
    store = DeadletterStore(tmp_path / "outbox.db")
    outbox = CardOutbox(transport, store)
    assert outbox.send("oc_1", card(), card_type="result", run_id="run-1") is None
    items = store.list()
    assert len(items) == 1
    assert items[0]["attempts"] == 3
    assert items[0]["run_id"] == "run-1"


def test_replay_success(tmp_path):
    store = DeadletterStore(tmp_path / "outbox.db")
    failing = FakeTransport(fail_times=10)
    outbox = CardOutbox(failing, store)
    outbox.send("oc_1", card(), card_type="result")
    item = store.list()[0]
    recovered = FakeTransport()
    assert CardOutbox(recovered, store).replay(item["id"]) is True
    assert store.list() == []


def test_replay_missing_returns_false(tmp_path):
    store = DeadletterStore(tmp_path / "outbox.db")
    assert CardOutbox(FakeTransport(), store).replay(999) is False


def test_deadletter_roundtrip_card_json(tmp_path):
    store = DeadletterStore(tmp_path / "outbox.db")
    store.add("result", "oc_1", card(), 3, "boom", "run-1")
    assert store.list()[0]["card"] == card()
