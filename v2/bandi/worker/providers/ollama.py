"""本机 Ollama 的 OpenAI 兼容适配器。

用于没有云端额度时的真实模型冒烟：Ollama 默认监听 127.0.0.1:11434，
其 `/v1/chat/completions` 兼容 OpenAI tools 协议。
"""

from __future__ import annotations

from .deepseek import DeepSeekProvider


class OllamaProvider(DeepSeekProvider):
    def __init__(self, *, model: str = "qwen3:4b",
                 base_url: str = "http://127.0.0.1:11434/v1",
                 timeout: float = 180.0, **kwargs):
        super().__init__(
            api_key=kwargs.pop("api_key", "ollama"),
            base_url=base_url,
            model=model,
            timeout=timeout,
            **kwargs,
        )
