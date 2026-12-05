from __future__ import annotations

from bandi.feishu.dedup import EventDedup
from bandi.ledger import JsonlLedger


def test_mark_and_seen(tmp_path):
    dedup = EventDedup(JsonlLedger(tmp_path / "events.jsonl"))
    assert dedup.seen("evt-1") is False
    dedup.mark("evt-1", event_type="im.message.receive_v1", dispatch_id="dsp-1")
    assert dedup.seen("evt-1") is True
    assert len(dedup) == 1


def test_reload_from_ledger(tmp_path):
    ledger_path = tmp_path / "events.jsonl"
    first = EventDedup(JsonlLedger(ledger_path))
    first.mark("evt-1", event_type="im.message.receive_v1")
    second = EventDedup(JsonlLedger(ledger_path))
    assert second.seen("evt-1") is True


def test_duplicate_mark_is_noop(tmp_path):
    dedup = EventDedup(JsonlLedger(tmp_path / "events.jsonl"))
    dedup.mark("evt-1", event_type="x")
    dedup.mark("evt-1", event_type="x")
    assert len(dedup) == 1
    assert len(JsonlLedger(tmp_path / "events.jsonl").load()) == 1


def test_rotation_by_size(tmp_path):
    path = tmp_path / "events.jsonl"
    ledger = JsonlLedger(path, max_bytes=1024)
    for index in range(20):
        ledger.append({"dedup_key": f"evt-{index}", "payload": "x" * 200})
    backups = list(tmp_path.glob("events.jsonl.*.bak"))
    assert backups
    assert path.exists()
    assert len(ledger.load()) < 20


def test_malformed_line_skipped(tmp_path):
    path = tmp_path / "events.jsonl"
    path.write_text('{"dedup_key":"evt-1"}\nnot-json\n', encoding="utf-8")
    assert len(JsonlLedger(path).load()) == 1
