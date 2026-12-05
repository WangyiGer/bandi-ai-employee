from __future__ import annotations

from types import SimpleNamespace

import pytest

pytest.importorskip("lark_oapi")
import lark_oapi as lark  # noqa: E402

from bandi.errors import NotWiredError  # noqa: E402
from bandi.feishu.transport import LarkTransport, TransportError  # noqa: E402


class FakeResponse:
    def __init__(self, code=0, msg="success", message_id="om_real_1"):
        self.code = code
        self.msg = msg
        self.data = SimpleNamespace(message_id=message_id)
        self.request_id = "req-1"

    def success(self):
        return self.code == 0


class FakeMessageApi:
    def __init__(self, response=None):
        self.response = response or FakeResponse()
        self.request = None

    def create(self, request):
        self.request = request
        return self.response


class FakeClient:
    def __init__(self, response=None):
        self.message_api = FakeMessageApi(response)
        self.im = SimpleNamespace(v1=SimpleNamespace(message=self.message_api))


def make_transport(client, **kwargs):
    return LarkTransport("app-id", "app-secret", lark_module=lark, client=client, **kwargs)


def test_send_card_builds_interactive_message():
    client = FakeClient()
    transport = make_transport(client)
    result = transport.send_card("oc_test", {"schema": "2.0", "header": {"title": {"content": "x"}}})
    assert result["data"]["message_id"] == "om_real_1"
    request = client.message_api.request
    assert request.receive_id_type == "chat_id"
    assert request.request_body.receive_id == "oc_test"
    assert request.request_body.msg_type == "interactive"
    assert '"schema":"2.0"' in request.request_body.content


def test_receive_id_type_inference():
    client = FakeClient()
    transport = make_transport(client)
    transport.send_card("ou_user", {"elements": []})
    assert client.message_api.request.receive_id_type == "open_id"
    transport.send_card("oc_chat", {"elements": []})
    assert client.message_api.request.receive_id_type == "chat_id"


def test_explicit_receive_id_type_wins():
    client = FakeClient()
    transport = make_transport(client, receive_id_type="open_id")
    transport.send_card("oc_chat", {"elements": []})
    assert client.message_api.request.receive_id_type == "open_id"


def test_send_failure_raises_without_secret():
    client = FakeClient(FakeResponse(code=99991400, msg="rate limited"))
    transport = make_transport(client)
    with pytest.raises(TransportError) as caught:
        transport.send_card("oc_test", {"elements": []})
    text = str(caught.value)
    assert "99991400" in text
    assert "app-secret" not in text


def test_missing_credentials_is_not_wired():
    with pytest.raises(NotWiredError):
        LarkTransport("", "", lark_module=lark, client=FakeClient())


def test_empty_receive_id_rejected():
    transport = make_transport(FakeClient())
    with pytest.raises(TransportError):
        transport.send_card("", {"elements": []})


def test_run_long_connection_builds_sdk_client():
    captured = {}

    class FakeWsClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def start(self):
            captured["started"] = True

    fake_lark = SimpleNamespace(
        EventDispatcherHandler=lark.EventDispatcherHandler,
        ws=SimpleNamespace(Client=FakeWsClient),
        LogLevel=lark.LogLevel,
    )
    transport = LarkTransport("app-id", "app-secret", lark_module=fake_lark,
                              client=FakeClient())
    transport.run_long_connection(SimpleNamespace())
    assert captured["app_id"] == "app-id"
    assert captured["app_secret"] == "app-secret"
    assert captured["started"] is True

