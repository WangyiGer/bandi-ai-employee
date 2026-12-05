from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
V2 = ROOT / "v2"
sys.path.insert(0, str(V2))

from bandi.contract import load_contract  # noqa: E402
from bandi.dispatch.models import from_text  # noqa: E402


@pytest.fixture(scope="session")
def contract():
    return load_contract(ROOT / "vendor" / "m1-contract")


@pytest.fixture()
def sample_dispatch():
    return from_text("修复登录页报错，别动支付模块", source="verify", requester="ou_test")


@pytest.fixture()
def feishu_event():
    def build(event_id: str, text: str, chat_id: str = "oc_test") -> dict:
        return {
            "schema": "2.0",
            "header": {"event_id": event_id, "event_type": "im.message.receive_v1"},
            "event": {
                "sender": {"sender_id": {"open_id": "ou_test"}},
                "message": {"chat_id": chat_id, "message_type": "text",
                            "content": json.dumps({"text": text}, ensure_ascii=False)},
            },
        }
    return build
