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


def ulid(now_ms: int | None = None, randomness: bytes | None = None) -> str:
    """26 字符 Crockford Base32 ULID：10 字符时间 + 16 字符随机。"""
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    randomness = os.urandom(10) if randomness is None else randomness
    if len(randomness) < 10:
        raise ValueError("randomness must be at least 10 bytes")
    time_part = _encode(now_ms & ((1 << 48) - 1), 10)
    random_part = _encode(int.from_bytes(randomness[:10], "big"), 16)
    return time_part + random_part


def run_id(now_ms: int | None = None, randomness: bytes | None = None) -> str:
    return "run-" + ulid(now_ms, randomness)[-16:]


def approval_id(now_ms: int | None = None, randomness: bytes | None = None) -> str:
    return "apv-" + ulid(now_ms, randomness)[-16:]


def dispatch_id(now_ms: int | None = None, randomness: bytes | None = None) -> str:
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    stamp = time.strftime("%Y%m%d", time.localtime(now_ms / 1000))
    return f"dsp-{stamp}-{ulid(now_ms, randomness)[-6:]}"


def event_id(now_ms: int | None = None, randomness: bytes | None = None) -> str:
    return "evt-" + ulid(now_ms, randomness)[-16:]
