from __future__ import annotations

from types import SimpleNamespace

import pytest

pytest.importorskip("lark_oapi")

from bandi.feishu.longconn import LarkLongConnection  # noqa: E402


class FakeGateway:
    def __init__(self):
        self.messages = []
        self.cards = []

    def handle_message_event(self, event):
        self.messages.append(event)
        return {"dup": False, "allowed": True}

    def handle_card_action(self, event):
        self.cards.append(event)
        return {"toast": "已放行", "decision": "approved"}


def make_connection(gateway, allowlist=None):
    return LarkLongConnection(
        app_id="app-id", app_secret="secret", gateway=gateway,
        lark_module=object(), operator_allowlist=allowlist,
    )


def message_event(event_id="evt-1", open_id="ou_user", sender_type="user"):
    return SimpleNamespace(
        schema="2.0",
        header=SimpleNamespace(event_id=event_id, event_type="im.message.receive_v1"),
        event=SimpleNamespace(
            sender=SimpleNamespace(sender_id=SimpleNamespace(open_id=open_id),
                                   sender_type=sender_type),
            message=SimpleNamespace(chat_id="oc_chat", message_type="text",
                                    content='{"text":"修复登录页"}'),
        ),
    )


def card_event(open_id="ou_user"):
    return SimpleNamespace(
        header=SimpleNamespace(event_id="evt-card-1"),
        event=SimpleNamespace(
            operator=SimpleNamespace(open_id=open_id),
            action=SimpleNamespace(value={"kind": "run_approval", "decision": "approved"}),
        ),
    )


def test_message_event_conversion():
    payload = make_connection(FakeGateway()).message_event_to_dict(message_event())
    assert payload["header"]["event_id"] == "evt-1"
    assert payload["event"]["sender"]["sender_id"]["open_id"] == "ou_user"
    assert payload["event"]["message"]["chat_id"] == "oc_chat"


def test_message_event_calls_gateway():
    gateway = FakeGateway()
    connection = make_connection(gateway)
    connection._on_message(message_event())
    assert gateway.messages[0]["header"]["event_id"] == "evt-1"


def test_message_from_app_is_ignored():
    gateway = FakeGateway()
    make_connection(gateway)._on_message(message_event(sender_type="app"))
    assert gateway.messages == []


def test_message_allowlist_blocks():
    gateway = FakeGateway()
    connection = make_connection(gateway, allowlist={"ou_owner"})
    connection._on_message(message_event(open_id="ou_other"))
    assert gateway.messages == []


def test_card_event_conversion_and_callback():
    gateway = FakeGateway()
    connection = make_connection(gateway, allowlist={"ou_owner"})
    payload = connection.card_event_to_dict(card_event("ou_owner"))
    assert payload["operator"]["open_id"] == "ou_owner"
    response = connection._on_card(card_event("ou_owner"))
    assert gateway.cards[0]["action"]["value"]["decision"] == "approved"
    assert response.toast.content == "已放行"


def test_card_allowlist_blocks_before_gateway():
    gateway = FakeGateway()
    connection = make_connection(gateway, allowlist={"ou_owner"})
    response = connection._on_card(card_event("ou_other"))
    assert gateway.cards == []
    assert "无权限" in response.toast.content
