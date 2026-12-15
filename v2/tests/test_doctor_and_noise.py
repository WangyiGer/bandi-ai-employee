from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from bandi.doctor import check_config, check_contracts, check_runtime, render, run
from bandi.feishu.log_quiet import DropUnsubscribedEventNoise, install
from bandi.feishu.longconn import LarkLongConnection


def _record(message: str) -> logging.LogRecord:
    return logging.LogRecord("Lark", logging.ERROR, __file__, 1, message, None, None)


def test_log_filter_drops_only_unsubscribed_event_noise():
    noise_filter = DropUnsubscribedEventNoise()
    assert noise_filter.filter(_record(
        "Lark handle message failed, err: processor not found, type: im.message.message_read_v1"
    )) is False
    assert noise_filter.filter(_record(
        "Lark receive message loop exit, err: received 3003 ping timeout"
    )) is True


def test_log_filter_install_is_idempotent():
    first = install()
    second = install()
    assert first is second
    logger = logging.getLogger("Lark")
    assert sum(isinstance(item, DropUnsubscribedEventNoise) for item in logger.filters) == 1


class _FakeGateway:
    def __init__(self):
        self.events = []

    def handle_message_event(self, payload):
        self.events.append(payload)
        return {"ok": True}


def _event(open_id: str, chat_id: str = "oc_1") -> dict:
    return {
        "schema": "2.0",
        "header": {"event_id": "evt-1", "event_type": "im.message.receive_v1"},
        "event": {
            "sender": {"sender_id": {"open_id": open_id}, "sender_type": "user"},
            "message": {"chat_id": chat_id, "message_type": "text",
                        "content": json.dumps({"text": "hello"})},
        },
    }


def test_longconn_records_inbound_and_allowlist(tmp_path: Path):
    state = tmp_path / "last-inbound.json"
    gateway = _FakeGateway()
    connection = LarkLongConnection(
        app_id="cli_x", app_secret="secret", gateway=gateway, lark_module=object(),
        operator_allowlist={"ou_ok"}, inbound_path=state,
    )

    connection._on_message(_event("ou_other"))
    assert gateway.events == []
    record = json.loads(state.read_text(encoding="utf-8"))
    assert record["total"] == 1
    assert record["allowed"] is False
    assert record["chat_id"] == "oc_1"

    connection._on_message(_event("ou_ok"))
    assert len(gateway.events) == 1
    record = json.loads(state.read_text(encoding="utf-8"))
    assert record["total"] == 2
    assert record["allowed"] is True
    assert record["event_id"] == "evt-1"


def test_longconn_without_state_path_still_forwards(tmp_path: Path):
    gateway = _FakeGateway()
    connection = LarkLongConnection(
        app_id="cli_x", app_secret="secret", gateway=gateway, lark_module=object(),
    )
    connection._on_message(_event("ou_any"))
    assert len(gateway.events) == 1


def _write_env(path: Path, values: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(f"{key}={value}" for key, value in values.items()) + "\n",
                    encoding="utf-8")


def test_doctor_config_checks_required_keys_and_m1_token(tmp_path: Path, monkeypatch):
    for name in ("FEISHU_APP_ID", "FEISHU_APP_SECRET", "FEISHU_OPERATOR_ALLOWLIST",
                 "BANDI_M1_TOKEN", "FEISHU_AGENT_API_KEY_ENV", "SENSENOVA_API_KEY",
                 "FEISHU_AGENT_PROVIDER"):
        monkeypatch.delenv(name, raising=False)
    _write_env(tmp_path / "var" / "feishu-uat" / ".env", {
        "FEISHU_APP_ID": "cli_test",
        "FEISHU_APP_SECRET": "x" * 32,
        "FEISHU_OPERATOR_ALLOWLIST": "ou_" + "a" * 33,
        "BANDI_M1_TOKEN": "t" * 32,
        "FEISHU_AGENT_PROVIDER": "openai",
        "FEISHU_AGENT_API_KEY_ENV": "SENSENOVA_API_KEY",
    })
    token_file = tmp_path / "var" / "autostart" / "m1-token.txt"
    token_file.parent.mkdir(parents=True, exist_ok=True)
    token_file.write_text("t" * 32, encoding="utf-8")

    checks: list[dict] = []
    check_config(tmp_path, checks)
    by_id = {item["id"]: item for item in checks}
    assert by_id["config.env_file"]["ok"] is True
    for name in ("feishu_app_id", "feishu_app_secret",
                 "feishu_operator_allowlist", "bandi_m1_token"):
        assert by_id[f"config.{name}"]["ok"] is True
    assert by_id["config.m1_token_file"]["ok"] is True
    assert by_id["config.sensenova_api_key"]["ok"] is False
    assert "SENSENOVA_API_KEY" in by_id["config.sensenova_api_key"]["detail"]


def test_doctor_contracts_detects_tampering(tmp_path: Path):
    contract = tmp_path / "vendor" / "m1-contract"
    (contract / "fixtures").mkdir(parents=True)
    target = contract / "fixtures" / "001.json"
    target.write_text('{"a":1}', encoding="utf-8")
    import hashlib
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    (contract / "FREEZE.sha256").write_text(f"{digest}  fixtures/001.json\n", encoding="utf-8")

    checks: list[dict] = []
    check_contracts(tmp_path, checks)
    assert checks[0]["ok"] is True

    target.write_text('{"a":2}', encoding="utf-8")
    checks = []
    check_contracts(tmp_path, checks)
    assert checks[0]["ok"] is False
    assert "001.json" in checks[0]["detail"]


def test_doctor_runtime_reports_stale_heartbeat_and_inbound(tmp_path: Path):
    heartbeat = tmp_path / "var" / "feishu-uat" / "service.heartbeat"
    heartbeat.parent.mkdir(parents=True)
    heartbeat.write_text("{}", encoding="utf-8")
    old = time.time() - 600
    import os
    os.utime(heartbeat, (old, old))
    inbound = tmp_path / "var" / "feishu-uat" / "last-inbound.json"
    inbound.write_text(json.dumps({"ts": old, "total": 3, "allowed": False}), encoding="utf-8")

    checks: list[dict] = []
    check_runtime(tmp_path, checks, "http://127.0.0.1:9")
    by_id = {item["id"]: item for item in checks}
    assert by_id["runtime.feishu_heartbeat"]["ok"] is False
    assert "陈旧" in by_id["runtime.feishu_heartbeat"]["detail"]
    assert by_id["runtime.feishu_inbound"]["ok"] is False
    assert "allowlist=拦截" in by_id["runtime.feishu_inbound"]["detail"]
    assert by_id["runtime.m1_health"]["level"] == "optional"


def test_doctor_run_fails_when_layout_missing(tmp_path: Path):
    report = run(tmp_path, m1_url="http://127.0.0.1:9")
    assert report["ok"] is False
    assert any(item.startswith("layout.") for item in report["required_failed"])
    text = render(report)
    assert "结论：" in text and "缺少" in text