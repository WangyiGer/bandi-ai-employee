from __future__ import annotations

import re

import pytest

from bandi.ids import approval_id, dispatch_id, parse_ulid, run_id, ulid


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


def test_parse_ulid_roundtrip():
    now_ms = 1_700_000_000_123
    randomness = bytes(range(10))
    value = ulid(now_ms=now_ms, randomness=randomness)
    parsed_now, parsed_random = parse_ulid(value)
    assert parsed_now == now_ms
    assert parsed_random == randomness


def test_parse_ulid_roundtrip_zero():
    value = ulid(now_ms=0, randomness=b"\x00" * 10)
    assert value == "0" * 26
    assert parse_ulid(value) == (0, b"\x00" * 10)


def test_parse_ulid_invalid_length():
    with pytest.raises(ValueError):
        parse_ulid("01")
    with pytest.raises(ValueError):
        parse_ulid("0" * 25)
    with pytest.raises(ValueError):
        parse_ulid("0" * 27)


def test_parse_ulid_invalid_characters():
    for bad in ("I", "L", "O", "U"):
        with pytest.raises(ValueError):
            parse_ulid("0" * 25 + bad)
    with pytest.raises(ValueError):
        parse_ulid("0" * 25 + "!")
    with pytest.raises(ValueError):
        parse_ulid("0" * 25 + "a")
