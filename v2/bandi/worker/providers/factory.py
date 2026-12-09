"""OpenAI 兼容 provider 工厂，供本地 Agent、Web 和自开发 CLI 共用。"""

from __future__ import annotations

import os

from .base import ProviderError
from .deepseek import DeepSeekProvider
from .ollama import OllamaProvider

PROVIDER_CHOICES = ("ollama", "openai")


def build_provider(provider: str, *, model: str, base_url: str, timeout: float,
                   api_key_env: str = "OPENAI_API_KEY",
                   api_key: str | None = None):
    """按名称构造 provider；默认保持本机 Ollama。

    openai 走 OpenAI 兼容端点，密钥只从参数或环境变量读取，不写日志。
    """
    name = (provider or "ollama").strip().lower()
    if name == "ollama":
        return OllamaProvider(
            model=model or "qwen3:4b",
            base_url=base_url or "http://127.0.0.1:11434/v1",
            timeout=timeout,
        )
    if name == "openai":
        key = (api_key if api_key is not None
               else os.environ.get(api_key_env, "")).strip()
        if not key:
            raise ProviderError(f"{api_key_env} is not configured")
        try:
            input_cost = int(os.environ.get("BANDI_MODEL_INPUT_COST_PER_1K_MICRO_USD", "0"))
            output_cost = int(os.environ.get("BANDI_MODEL_OUTPUT_COST_PER_1K_MICRO_USD", "0"))
        except ValueError as exc:
            raise ProviderError("model cost config must be an integer") from exc
        return DeepSeekProvider(
            api_key=key,
            base_url=base_url or None,
            model=model or "deepseek-chat",
            timeout=timeout,
            input_cost_per_1k_micro_usd=max(0, input_cost),
            output_cost_per_1k_micro_usd=max(0, output_cost),
        )
    raise ValueError(f"unsupported provider: {provider}")


def probe_provider(provider, timeout: float = 3.0) -> tuple[bool, str]:
    """尽量做真实探测；没有 probe 的 provider 视为已构造、未知但可用。"""
    probe = getattr(provider, "probe", None)
    if not callable(probe):
        return True, ""
    try:
        ready, error = probe(timeout)
        return bool(ready), str(error)
    except Exception as exc:  # noqa: BLE001 - 健康检查不能抛出
        return False, f"{type(exc).__name__}: {exc}"
