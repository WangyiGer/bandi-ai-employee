from __future__ import annotations

import pytest

from bandi.jcs import CanonicalizationError, canonicalize, first_diff_offset, sha256_hex


def test_sorts_keys():
    assert canonicalize({"b": 1, "a": 2}) == '{"a":2,"b":1}'


def test_keeps_unicode_raw():
    assert canonicalize({"text": "中文🚀"}) == '{"text":"中文🚀"}'


def test_escapes_control_characters():
    assert canonicalize("\u0001") == '"\\u0001"'
    assert canonicalize("a\nb") == '"a\\nb"'
    assert canonicalize('"') == '"\\""'


def test_rejects_float_money():
    with pytest.raises(CanonicalizationError):
        canonicalize(1.0)
    with pytest.raises(CanonicalizationError):
        canonicalize({"amount": 0.5})


def test_empty_object_digest():
    assert sha256_hex({}) == "44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a"


def test_nested_lists_and_nulls():
    assert canonicalize({"a": [1, True, None], "b": {"z": 0}}) == '{"a":[1,true,null],"b":{"z":0}}'


def test_first_diff_offset():
    assert first_diff_offset(b"abc", b"abd") == 2
    assert first_diff_offset(b"abc", b"abc") is None
    assert first_diff_offset(b"ab", b"abc") == 2


def test_bool_is_not_int():
    assert canonicalize(True) == "true"
    assert canonicalize(1) == "1"


def test_key_order_does_not_change_digest():
    first = {"b": 2, "a": 1}
    second = {"a": 1, "b": 2}
    assert sha256_hex(first) == sha256_hex(second)
