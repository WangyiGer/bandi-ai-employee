from __future__ import annotations

import pytest

from bandi.worker.providers.base import ProviderError
from bandi.worker.providers.deepseek import DeepSeekProvider


def test_chat_parses_tool_calls_and_usage():
    calls = []

    def fake_post(url, headers, payload, timeout):
        calls.append((url, headers, payload, timeout))
        return {
            "choices": [{"message": {
                "content": "我先读文件",
                "tool_calls": [{"id": "call-1", "type": "function",
                                "function": {"name": "fs.read",
                                             "arguments": '{"path":"README.md"}'}}],
            }}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20},
        }

    provider = DeepSeekProvider("sk-test", http_post=fake_post,
                                input_cost_per_1k_micro_usd=1000,
                                output_cost_per_1k_micro_usd=2000)
    response = provider.chat([{"role": "user", "content": "读 README"}],
                             tools=[{"type": "function", "function": {"name": "fs.read"}}])
    assert response.content == "我先读文件"
    assert response.tool_calls[0].name == "fs.read"
    assert response.tool_calls[0].arguments == {"path": "README.md"}
    assert response.usage.prompt_tokens == 100
    assert response.usage.cost_micro_usd == 140
    assert calls[0][0].endswith("/chat/completions")
    assert calls[0][1]["Authorization"] == "Bearer sk-test"


def test_missing_key_is_provider_error(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with pytest.raises(ProviderError):
        DeepSeekProvider("", http_post=None)


def test_bad_tool_arguments():
    def fake_post(url, headers, payload, timeout):
        return {"choices": [{"message": {"tool_calls": [
            {"id": "c", "function": {"name": "fs.read", "arguments": "not-json"}}
        ]}}]}

    provider = DeepSeekProvider("sk-test", http_post=fake_post)
    with pytest.raises(ProviderError):
        provider.chat([{"role": "user", "content": "x"}])


def test_http_timeout_is_provider_error(monkeypatch):
    from bandi.worker.providers import deepseek

    def timeout(*args, **kwargs):
        raise TimeoutError("timed out")

    monkeypatch.setattr(deepseek.urllib.request, "urlopen", timeout)
    provider = DeepSeekProvider("sk-test", http_post=None)
    with pytest.raises(ProviderError) as caught:
        provider.chat([{"role": "user", "content": "x"}])
    assert caught.value.retryable is True
    assert "timed out" in str(caught.value)


def test_base_url_with_v1():
    provider = DeepSeekProvider("sk-test", base_url="https://example.test/v1",
                                http_post=lambda *args: {"choices": []})
    assert provider._endpoint() == "https://example.test/v1/chat/completions"
