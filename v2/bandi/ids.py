"""ULID 与派单编号。"""

from __future__ import annotations

import os
import time

CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def _encode(value: int, length: int) -> str:
    chars = []
    for _ in range(length):
        chars.append(CROCKFORD[value & 31])
        value >>= 5
    return "".join(reversed(chars))


def _decode(value: str) -> int:
    result = 0
    for ch in value:
        result = (result << 5) | CROCKFORD.index(ch)
    return result


def ulid(now_ms: int | None = None, randomness: bytes | None = None) -> str:
    """26 字符 Crockford Base32 ULID：10 字符时间 + 16 字符随机。"""
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    randomness = os.urandom(10) if randomness is None else randomness
    if len(randomness) < 10:
        raise ValueError("randomness must be at least 10 bytes")
    time_part = _encode(now_ms & ((1 << 48) - 1), 10)
    random_part = _encode(int.from_bytes(randomness[:10], "big"), 16)
    return time_part + random_part


def parse_ulid(value: str) -> tuple[int, bytes]:
    """解析 26 字符 Crockford Base32 ULID，返回 (48 位毫秒时间戳, 10 字节随机数)。

    字符 I/L/O/U 非法；长度或字符非法抛 ValueError。
    """
    if not isinstance(value, str):
        raise ValueError("value must be a string")
    if len(value) != 26:
        raise ValueError("ULID must be exactly 26 characters")
    for ch in value:
        if ch not in CROCKFORD:
            raise ValueError(f"invalid ULID character: {ch!r}")
    time_value = _decode(value[:10])
    random_value = _decode(value[10:])
    now_ms = time_value & ((1 << 48) - 1)
    randomness = random_value.to_bytes(10, "big")
    return now_ms, randomness


def run_id(now_ms: int | None = None, randomness: bytes | None = None) -> str:
    return "run-" + ulid(now_ms, randomness)[-16:]


def parse_run_id(value: str) -> bytes:
    """解析 20 字符 run ID（run- 前缀 + 16 字符 Crockford Base32），返回 10 字节随机数。

    前缀、长度或字符非法抛 ValueError。
    """
    if not isinstance(value, str):
        raise ValueError("value must be a string")
    if len(value) != 20:
        raise ValueError("run ID must be exactly 20 characters")
    if not value.startswith("run-"):
        raise ValueError("run ID must start with 'run-'")
    body = value[4:]
    for ch in body:
        if ch not in CROCKFORD:
            raise ValueError(f"invalid run ID character: {ch!r}")
    random_value = _decode(body)
    return random_value.to_bytes(10, "big")


def approval_id(now_ms: int | None = None, randomness: bytes | None = None) -> str:
    return "apv-" + ulid(now_ms, randomness)[-16:]


def parse_approval_id(value: str) -> bytes:
    """解析 20 字符审批 ID（apv- 前缀 + 16 字符 Crockford Base32），返回 10 字节随机数。

    前缀、长度或字符非法抛 ValueError。
    """
    if not isinstance(value, str):
        raise ValueError("value must be a string")
    if len(value) != 20:
        raise ValueError("approval ID must be exactly 20 characters")
    if not value.startswith("apv-"):
        raise ValueError("approval ID must start with 'apv-'")
    body = value[4:]
    for ch in body:
        if ch not in CROCKFORD:
            raise ValueError(f"invalid approval ID character: {ch!r}")
    random_value = _decode(body)
    return random_value.to_bytes(10, "big")


def dispatch_id(now_ms: int | None = None, randomness: bytes | None = None) -> str:
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    stamp = time.strftime("%Y%m%d", time.localtime(now_ms / 1000))
    return f"dsp-{stamp}-{ulid(now_ms, randomness)[-6:]}"


def event_id(now_ms: int | None = None, randomness: bytes | None = None) -> str:
    return "evt-" + ulid(now_ms, randomness)[-16:]


def parse_event_id(value: str) -> bytes:
    """解析 20 字符事件 ID（evt- 前缀 + 16 字符 Crockford Base32），返回 10 字节随机数。

    前缀、长度或字符非法抛 ValueError。
    """
    if not isinstance(value, str):
        raise ValueError("value must be a string")
    if len(value) != 20:
        raise ValueError("event ID must be exactly 20 characters")
    if not value.startswith("evt-"):
        raise ValueError("event ID must start with 'evt-'")
    body = value[4:]
    for ch in body:
        if ch not in CROCKFORD:
            raise ValueError(f"invalid event ID character: {ch!r}")
    random_value = _decode(body)
    return random_value.to_bytes(10, "big")
