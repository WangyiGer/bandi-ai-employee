"""本机 Ollama 的 OpenAI 兼容适配器。

用于没有云端额度时的真实模型冒烟：Ollama 默认监听 127.0.0.1:11434，
其 `/v1/chat/completions` 兼容 OpenAI tools 协议。
"""

from __future__ import annotations

import urllib.error
import urllib.request

from .deepseek import DeepSeekProvider


def probe_model(base_url: str, timeout: float = 2.0) -> tuple[bool, str]:
    """探测 Ollama 的 OpenAI 兼容 /models；网络访问只留在 provider 层。"""
    try:
        request = urllib.request.Request(
            base_url.rstrip("/") + "/models",
            headers={"Accept": "application/json"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return 200 <= int(getattr(response, "status", 0)) < 300, ""
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return False, f"{type(exc).__name__}: {exc}"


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
