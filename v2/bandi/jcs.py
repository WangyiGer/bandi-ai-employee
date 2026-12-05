"""RFC 8785 风格的最小 JCS 规范化实现。

约束（写进冻结契约）：
- 只允许整数金额，遇到 float 直接拒绝，避免 1.0 / 1 两端不一致；
- 对象键按 UTF-16 code unit 排序（Java String.compareTo 与之一致）；
- 输出 UTF-8、无 BOM、无多余空白；
- 字符串只做 JSON 必要转义，非 ASCII 原样输出。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any


class CanonicalizationError(ValueError):
    """输入无法按契约规范化。"""


def _escape_string(value: str) -> str:
    # json.dumps 的转义规则与 JCS 对齐：\" \\ \b \f \n \r \t，其余控制字符 \u00xx。
    return json.dumps(value, ensure_ascii=False)


def _sort_key(key: str) -> bytes:
    # UTF-16BE 的字节序 == UTF-16 code unit 的字典序，和 Java String.compareTo 一致。
    try:
        return key.encode("utf-16-be")
    except UnicodeEncodeError as exc:  # pragma: no cover - 仅防御
        raise CanonicalizationError(f"key is not valid UTF-16: {key!r}") from exc


def canonicalize(value: Any) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, float):
        raise CanonicalizationError("floats are forbidden by contract; use integer micro-USD")
    if isinstance(value, str):
        if any(0xD800 <= ord(ch) <= 0xDFFF for ch in value):
            raise CanonicalizationError("lone surrogate is not allowed")
        return _escape_string(value)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(canonicalize(item) for item in value) + "]"
    if isinstance(value, dict):
        for key in value:
            if not isinstance(key, str):
                raise CanonicalizationError(f"object key must be str, got {type(key).__name__}")
        items = sorted(value.items(), key=lambda kv: _sort_key(kv[0]))
        return "{" + ",".join(
            f"{_escape_string(key)}:{canonicalize(item)}" for key, item in items
        ) + "}"
    raise CanonicalizationError(f"unsupported type: {type(value).__name__}")


def canonical_bytes(value: Any) -> bytes:
    return canonicalize(value).encode("utf-8")


def sha256_hex_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_hex(value: Any) -> str:
    return sha256_hex_bytes(canonical_bytes(value))


def first_diff_offset(left: bytes, right: bytes) -> int | None:
    """返回首个差异字节偏移；完全一致返回 None。"""
    limit = min(len(left), len(right))
    for index in range(limit):
        if left[index] != right[index]:
            return index
    if len(left) != len(right):
        return limit
    return None
