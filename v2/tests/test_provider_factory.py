from __future__ import annotations

import pytest

from bandi.worker.providers.base import ProviderError
from bandi.worker.providers.deepseek import DeepSeekProvider
from bandi.worker.providers.factory import build_provider
from bandi.worker.providers.ollama import OllamaProvider


def test_build_provider_defaults_to_ollama():
    provider = build_provider(
        "ollama", model="qwen3:4b", base_url="http://127.0.0.1:11434/v1",
        timeout=10,
    )
    assert isinstance(provider, OllamaProvider)
    assert provider.model == "qwen3:4b"


def test_build_provider_openai_reads_key_from_env(monkeypatch):
    monkeypatch.setenv("TEST_PROVIDER_KEY", "sk-test")
    provider = build_provider(
        "openai", model="test-model", base_url="https://example.test/v1",
        timeout=10, api_key_env="TEST_PROVIDER_KEY",
    )
    assert isinstance(provider, DeepSeekProvider)
    assert provider.model == "test-model"
    assert provider.base_url == "https://example.test/v1"


def test_build_provider_openai_requires_key(monkeypatch):
    monkeypatch.delenv("TEST_PROVIDER_KEY", raising=False)
    with pytest.raises(ProviderError, match="TEST_PROVIDER_KEY is not configured"):
        build_provider(
            "openai", model="test-model", base_url="https://example.test/v1",
            timeout=10, api_key_env="TEST_PROVIDER_KEY",
        )


def test_build_provider_rejects_unknown_name():
    with pytest.raises(ValueError, match="unsupported provider"):
        build_provider("unknown", model="m", base_url="", timeout=10)
