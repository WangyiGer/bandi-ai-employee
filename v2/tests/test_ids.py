from __future__ import annotations

import re

from bandi.ids import approval_id, dispatch_id, run_id, ulid


def test_ulid_length_and_alphabet():
    value = ulid()
    assert len(value) == 26
    assert re.fullmatch(r"[0-9A-HJKMNP-TV-Z]{26}", value)


def test_deterministic_ulid():
    first = ulid(now_ms=0, randomness=b"\x01" * 10)
    second = ulid(now_ms=0, randomness=b"\x01" * 10)
    assert first == second
    assert first.startswith("0000000000")


def test_prefixed_ids():
    assert run_id().startswith("run-")
    assert approval_id().startswith("apv-")
    assert re.fullmatch(r"dsp-\d{8}-[0-9A-Z]{6}", dispatch_id())
