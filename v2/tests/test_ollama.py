from __future__ import annotations

from bandi.worker.providers.ollama import OllamaProvider


def test_ollama_provider_defaults_and_response():
    def fake_post(url, headers, payload, timeout):
        assert url == "http://127.0.0.1:11434/v1/chat/completions"
        assert payload["model"] == "qwen3:4b"
        return {"choices": [{"message": {"content": "OK"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1}}

    provider = OllamaProvider(http_post=fake_post)
    response = provider.chat([{"role": "user", "content": "hi"}])
    assert response.content == "OK"
