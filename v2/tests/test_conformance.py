from __future__ import annotations

import json
from pathlib import Path

import pytest

from bandi import conformance
from bandi.contract import load_contract
from bandi.jcs import canonicalize, sha256_hex

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = sorted((ROOT / "vendor" / "m1-contract" / "fixtures").glob("*.json"))


def _compute(op: str, payload: dict, contract) -> dict:
    if op == "idempotency_key":
        return {"idempotency_key": conformance.idempotency_key(payload["dispatch"])}
    if op == "canonical_echo":
        return payload
    if op == "transition":
        return contract.transition(payload["from"], payload["to"])
    if op == "budget_reserve":
        return conformance.budget_reserve(payload["limit"], payload["spent"],
                                          payload["reserved"], payload["request"])
    if op == "budget_charge":
        return conformance.budget_charge(payload["limit"], payload["spent"],
                                         payload["reserved"], payload["charge"])
    if op == "pep":
        return contract.pep(payload["capability_tier"], payload["tool"])
    if op == "finish_plan":
        return conformance.finish_plan(payload["attempts"], payload["requested_outcome"])
    if op == "audit_digest":
        return {"digest": conformance.audit_digest(
            payload["run_id"], payload["seq_no"], payload["event_type"],
            payload["payload"], payload["prev_digest"])}
    raise AssertionError(f"unknown op: {op}")


@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: p.stem)
def test_golden_bytes(path, contract):
    fixture = json.loads(path.read_text(encoding="utf-8"))
    actual = _compute(fixture["op"], fixture["input"], contract)
    assert canonicalize(actual) == canonicalize(fixture["expected"])
    assert sha256_hex(actual) == fixture["expected_sha256"]


def test_fixture_count_is_fourteen():
    assert len(FIXTURES) == 14
