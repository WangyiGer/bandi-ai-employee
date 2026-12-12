from __future__ import annotations

import json

import requests

from bandi.feishu.preflight import (
    build_env,
    check_m1,
    load_env_file,
    run_preflight,
)


def test_load_env_file_supports_comments_export_and_quotes(tmp_path):
    path = tmp_path / ".env"
    path.write_text(
        "# comment\n"
        "export FEISHU_APP_ID=\"cli_test_01\"\n"
        "FEISHU_APP_SECRET='secret-01'\n"
        "BAD LINE\n"
        "EMPTY=\n",
        encoding="utf-8",
    )
    values = load_env_file(path)
    assert values["FEISHU_APP_ID"] == "cli_test_01"
    assert values["FEISHU_APP_SECRET"] == "secret-01"
    assert values["EMPTY"] == ""
    assert "BAD LINE" not in values


def test_build_env_prefers_process_values():
    merged = build_env({"FEISHU_APP_ID": "from-file"}, {"FEISHU_APP_ID": "from-process"})
    assert merged["FEISHU_APP_ID"] == "from-process"
    merged = build_env({"FEISHU_APP_ID": "from-file"}, {})
    assert merged["FEISHU_APP_ID"] == "from-file"


def test_config_reports_missing_secret_without_echoing_it(tmp_path):
    path = tmp_path / ".env"
    path.write_text("FEISHU_APP_ID=cli_test\nFEISHU_OPERATOR_ALLOWLIST=ou_user_01\n", encoding="utf-8")
    report = run_preflight(path, process={})
    assert report["ok"] is False
    assert any(item["id"] == "env.app_secret" and item["status"] == "fail" for item in report["checks"])
    text = json.dumps(report, ensure_ascii=False)
    assert "secret-" not in text


def test_config_accepts_valid_ollama_setup(tmp_path):
    path = tmp_path / ".env"
    path.write_text(
        "FEISHU_APP_ID=cli_test\n"
        "FEISHU_APP_SECRET=secret-value-123456\n"
        "FEISHU_OPERATOR_ALLOWLIST=ou_user_01,ou_user_02\n"
        "FEISHU_AGENT_PROVIDER=ollama\n"
        "FEISHU_AGENT_MODEL=qwen3:4b\n"
        "BANDI_M1_TOKEN=m1-token\n",
        encoding="utf-8",
    )
    report = run_preflight(path, process={})
    assert report["ok"] is True
    assert all(item["status"] == "pass" for item in report["checks"] if item["level"] == "required")
    text = json.dumps(report, ensure_ascii=False)
    assert "secret-value-123456" not in text
    assert "m1-token" not in text


def test_process_env_can_satisfy_preflight_without_file(tmp_path):
    report = run_preflight(
        tmp_path / "missing.env",
        process={
            "FEISHU_APP_ID": "cli_test",
            "FEISHU_APP_SECRET": "secret-value-123456",
            "FEISHU_OPERATOR_ALLOWLIST": "ou_user_01",
            "FEISHU_AGENT_PROVIDER": "ollama",
            "FEISHU_AGENT_MODEL": "qwen3:4b",
        },
    )
    assert report["ok"] is True
    assert any(item["id"] == "env.file" and item["status"] == "fail" for item in report["checks"])


def test_config_rejects_malformed_allowlist(tmp_path):
    path = tmp_path / ".env"
    path.write_text(
        "FEISHU_APP_ID=cli_test\n"
        "FEISHU_APP_SECRET=secret-value\n"
        "FEISHU_OPERATOR_ALLOWLIST=user_not_open_id\n"
        "FEISHU_AGENT_PROVIDER=ollama\n",
        encoding="utf-8",
    )
    report = run_preflight(path, process={})
    assert report["ok"] is False
    assert any(item["id"] == "env.operator_allowlist_format" and item["status"] == "fail"
               for item in report["checks"])


class FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200):
        self.payload = payload
        self.status_code = status_code

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self, token_code: int = 0):
        self.token_code = token_code
        self.posts = []
        self.gets = []

    def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        if self.token_code != 0:
            return FakeResponse({"code": self.token_code, "msg": "invalid app credentials"})
        return FakeResponse({"code": 0, "tenant_access_token": "tenant-token-01"})

    def get(self, url, **kwargs):
        self.gets.append((url, kwargs))
        if url.endswith("/bot/v3/info"):
            return FakeResponse({"code": 0, "bot": {"app_name": "bandi-test"}})
        if "/im/v1/chats" in url:
            return FakeResponse({"code": 0, "data": {"items": []}})
        if url.endswith("/health"):
            return FakeResponse({"status": "ok"})
        if url.endswith("/admin/halt"):
            return FakeResponse({"halted": False}, 200)
        return FakeResponse({"code": 99991663, "msg": "not found"}, 404)


def test_online_checks_tenant_token_bot_and_chat_scope(tmp_path):
    path = tmp_path / ".env"
    path.write_text(
        "FEISHU_APP_ID=cli_test\n"
        "FEISHU_APP_SECRET=secret-value\n"
        "FEISHU_OPERATOR_ALLOWLIST=ou_user_01\n"
        "FEISHU_AGENT_PROVIDER=ollama\n"
        "BANDI_M1_TOKEN=m1-token\n",
        encoding="utf-8",
    )
    session = FakeSession()
    report = run_preflight(path, online=True, process={}, session=session)
    assert report["ok"] is True
    ids = {item["id"] for item in report["checks"]}
    assert {"feishu.tenant_token", "feishu.bot_info", "feishu.chat_scope", "m1.health", "m1.token"} <= ids
    assert "tenant-token-01" not in json.dumps(report, ensure_ascii=False)


def test_online_reports_invalid_credentials_without_token(tmp_path):
    path = tmp_path / ".env"
    path.write_text(
        "FEISHU_APP_ID=cli_test\n"
        "FEISHU_APP_SECRET=secret-value\n"
        "FEISHU_OPERATOR_ALLOWLIST=ou_user_01\n"
        "FEISHU_AGENT_PROVIDER=ollama\n",
        encoding="utf-8",
    )
    report = run_preflight(path, online=True, process={}, session=FakeSession(token_code=10003))
    assert report["ok"] is False
    assert any(item["id"] == "feishu.tenant_token" and item["status"] == "fail"
               for item in report["checks"])


class DownSession:
    def get(self, url, **kwargs):
        raise requests.ConnectionError("connection refused")


def test_require_m1_fails_when_unreachable():
    checks = check_m1({"BANDI_M1_URL": "http://127.0.0.1:1"}, session=DownSession(), required=True)
    assert checks[0]["status"] == "fail"
    assert checks[0]["level"] == "required"
