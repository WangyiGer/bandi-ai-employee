from __future__ import annotations

from bandi import config
from bandi.startup import validate


def test_contract_and_paths_validate():
    result = validate(check_contract=True)
    assert result["ok"] is True, result["errors"]


def test_require_feishu_fails_fast(monkeypatch):
    monkeypatch.setattr(config, "FEISHU_APP_ID", "")
    monkeypatch.setattr(config, "FEISHU_APP_SECRET", "")
    monkeypatch.setattr(config, "FEISHU_OPERATOR_ALLOWLIST", "")
    result = validate(require_feishu=True, check_contract=False)
    assert result["ok"] is False
    assert any("FEISHU_APP_ID" in item for item in result["errors"])


def test_require_model_checks_env(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    result = validate(require_model=True, check_contract=False)
    assert result["ok"] is False
    assert any("DEEPSEEK_API_KEY" in item for item in result["errors"])


def test_service_check_fails_without_feishu_credentials(monkeypatch):
    from bandi.feishu.service import main
    monkeypatch.setattr(config, "FEISHU_APP_ID", "")
    monkeypatch.setattr(config, "FEISHU_APP_SECRET", "")
    monkeypatch.setattr(config, "FEISHU_OPERATOR_ALLOWLIST", "")
    assert main(["--check"]) == 1
