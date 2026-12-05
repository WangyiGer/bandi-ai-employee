"""Provider 包：默认 fake 用于离线测试；真实 DeepSeek 显式启用。"""

from __future__ import annotations

from .base import Provider, ProviderError, ProviderResponse, ToolCall, Usage
from .deepseek import DeepSeekProvider

__all__ = ["Provider", "ProviderError", "ProviderResponse", "ToolCall", "Usage", "DeepSeekProvider"]
