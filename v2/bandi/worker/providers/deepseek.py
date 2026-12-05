"""DeepSeek（OpenAI 兼容）Provider。

只从环境变量读 key；不打印 Authorization；测试可注入 `http_post`。
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any, Callable

from ... import config
from .base import ProviderError, ProviderResponse, ToolCall, Usage

HttpPost = Callable[[str, dict[str, str], dict[str, Any], float], dict[str, Any]]


def _default_http_post(url: str, headers: dict[str, str], payload: dict[str, Any],
                       timeout: float) -> dict[str, Any]:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    request = urllib.request.Request(url, data=data, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(4 * 1024 * 1024)
    except urllib.error.HTTPError as exc:
        body = exc.read(4096).decode("utf-8", "replace")
        raise ProviderError(f"model HTTP {exc.code}: {body[:300]}", status=exc.code,
                            retryable=exc.code in (429, 500, 502, 503, 504)) from exc
    except urllib.error.URLError as exc:
        raise ProviderError(f"model network error: {exc.reason}", retryable=True) from exc
    except TimeoutError as exc:
        raise ProviderError(f"model request timed out after {timeout:g}s",
                            retryable=True) from exc
    except OSError as exc:
        raise ProviderError(f"model network error: {type(exc).__name__}: {exc}",
                            retryable=True) from exc
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProviderError("model returned invalid JSON") from exc
    if not isinstance(value, dict):
        raise ProviderError("model returned non-object JSON")
    return value


class DeepSeekProvider:
    def __init__(self, api_key: str | None = None, *, base_url: str | None = None,
                 model: str | None = None, timeout: float | None = None,
                 http_post: HttpPost | None = None,
                 input_cost_per_1k_micro_usd: int = 0,
                 output_cost_per_1k_micro_usd: int = 0):
        self.api_key = api_key or os.environ.get("DEEPSEEK_API_KEY", "")
        self.base_url = (base_url or os.environ.get("DEEPSEEK_BASE_URL")
                         or "https://api.deepseek.com").rstrip("/")
        self.model = model or os.environ.get("DEEPSEEK_MODEL") or "deepseek-flash"
        self.timeout = timeout or float(os.environ.get("BANDI_MODEL_TIMEOUT_SEC", "60"))
        self.input_cost = int(input_cost_per_1k_micro_usd)
        self.output_cost = int(output_cost_per_1k_micro_usd)
        self._http_post = http_post or _default_http_post
        if not self.api_key and http_post is None:
            raise ProviderError("DEEPSEEK_API_KEY is not configured")

    def _endpoint(self) -> str:
        if self.base_url.endswith("/chat/completions"):
            return self.base_url
        if self.base_url.endswith("/v1"):
            return self.base_url + "/chat/completions"
        return self.base_url + "/chat/completions"

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
             **kwargs: Any) -> ProviderResponse:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": kwargs.get("temperature", 0.0),
            "stream": False,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = kwargs.get("tool_choice", "auto")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Bearer {self.api_key}",
        }
        value = self._http_post(self._endpoint(), headers, payload, self.timeout)
        choices = value.get("choices") or []
        if not choices:
            raise ProviderError("model response missing choices")
        message = (choices[0] or {}).get("message") or {}
        content = str(message.get("content") or "")
        tool_calls: list[ToolCall] = []
        for index, item in enumerate(message.get("tool_calls") or []):
            function = item.get("function") or {}
            raw_args = function.get("arguments") or "{}"
            try:
                arguments = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except (json.JSONDecodeError, TypeError) as exc:
                raise ProviderError(f"model tool arguments are not JSON: {raw_args[:120]}") from exc
            tool_calls.append(ToolCall(
                call_id=str(item.get("id") or f"call-{index}"),
                name=str(function.get("name") or ""),
                arguments=arguments if isinstance(arguments, dict) else {},
            ))
        usage_raw = value.get("usage") or {}
        prompt_tokens = int(usage_raw.get("prompt_tokens") or 0)
        completion_tokens = int(usage_raw.get("completion_tokens") or 0)
        cost = ((prompt_tokens * self.input_cost + completion_tokens * self.output_cost) // 1000)
        return ProviderResponse(
            content=content,
            tool_calls=tool_calls,
            usage=Usage(prompt_tokens, completion_tokens, cost),
            raw=value,
        )
