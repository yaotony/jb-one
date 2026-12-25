"""Anthropic Messages API 的 Provider（ADR-0014，第一版唯一可用的 Provider）。

- 用官方 SDK `anthropic.AsyncAnthropic`；SDK 自己的重試關掉（`max_retries=0`），
  由 Gateway 統一處理。
- 支援 system、tool use、串流；`thinking` 不送（使用模型預設）。回應裡的 thinking 區塊原樣保留，
  多輪工具呼叫時要帶回下一次請求。
- `temperature` 只有呼叫端明確給值才送（新模型不接受非預設值）。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import anthropic

from jb_one_llm.errors import ProviderError
from jb_one_llm.types import (
    ContentBlock,
    GatewayRequest,
    ImageBlock,
    Message,
    OutputBlock,
    ProviderResponse,
    ProviderStreamDone,
    ProviderStreamEvent,
    RedactedThinkingBlock,
    TextBlock,
    TextDelta,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
    Usage,
)


def _block_param(block: ContentBlock) -> dict[str, Any]:
    if isinstance(block, TextBlock):
        return {"type": "text", "text": block.text}
    if isinstance(block, ImageBlock):
        return {
            "type": "image",
            "source": {"type": "base64", "media_type": block.media_type, "data": block.data},
        }
    if isinstance(block, ToolUseBlock):
        return {"type": "tool_use", "id": block.id, "name": block.name, "input": block.input}
    if isinstance(block, ToolResultBlock):
        content: str | list[dict[str, Any]] = (
            block.content
            if isinstance(block.content, str)
            else [{"type": "text", "text": item.text} for item in block.content]
        )
        return {
            "type": "tool_result",
            "tool_use_id": block.tool_use_id,
            "content": content,
            "is_error": block.is_error,
        }
    if isinstance(block, ThinkingBlock):
        return {"type": "thinking", "thinking": block.thinking, "signature": block.signature}
    return {"type": "redacted_thinking", "data": block.data}


def _message_param(message: Message) -> dict[str, Any]:
    if isinstance(message.content, str):
        return {"role": message.role, "content": message.content}
    return {"role": message.role, "content": [_block_param(b) for b in message.content]}


def build_params(request: GatewayRequest) -> dict[str, Any]:
    """GatewayRequest → `messages.create` 的參數（不含 timeout）。"""
    if request.model is None:
        raise ValueError("request.model 必須由 Gateway 先填入")
    params: dict[str, Any] = {
        "model": request.model,
        "max_tokens": request.max_tokens,
        "messages": [_message_param(m) for m in request.messages],
    }
    if request.system:
        params["system"] = request.system
    if request.tools:
        params["tools"] = [
            {"name": t.name, "description": t.description, "input_schema": t.input_schema}
            for t in request.tools
        ]
    if request.tool_choice is not None:
        choice: dict[str, Any] = {"type": request.tool_choice.type}
        if request.tool_choice.type == "tool":
            choice["name"] = request.tool_choice.name
        params["tool_choice"] = choice
    if request.temperature is not None:
        params["temperature"] = request.temperature
    return params


def _output_block(block: Any) -> OutputBlock | None:
    kind = getattr(block, "type", None)
    if kind == "text":
        return TextBlock(text=block.text)
    if kind == "tool_use":
        raw_input = block.input if isinstance(block.input, dict) else {}
        return ToolUseBlock(id=block.id, name=block.name, input=dict(raw_input))
    if kind == "thinking":
        return ThinkingBlock(thinking=block.thinking or "", signature=block.signature or "")
    if kind == "redacted_thinking":
        return RedactedThinkingBlock(data=block.data)
    return None


def convert_message(message: Any) -> ProviderResponse:
    blocks = [converted for b in message.content if (converted := _output_block(b)) is not None]
    usage = message.usage
    return ProviderResponse(
        model=str(message.model),
        content=blocks,
        usage=Usage(
            input_tokens=int(getattr(usage, "input_tokens", 0) or 0),
            output_tokens=int(getattr(usage, "output_tokens", 0) or 0),
        ),
        stop_reason=message.stop_reason,
    )


def _retry_after(response: Any) -> float | None:
    try:
        value = response.headers.get("retry-after")
        return None if value is None else float(value)
    except (AttributeError, TypeError, ValueError):
        return None


def translate_error(exc: Exception) -> ProviderError:
    """SDK 例外 → ProviderError。訊息只放狀態碼與錯誤類型，不放請求內容或 key。"""
    if isinstance(exc, anthropic.APITimeoutError):
        return ProviderError("timeout", "Anthropic API 逾時")
    if isinstance(exc, anthropic.RateLimitError):
        return ProviderError(
            "rate_limit",
            "Anthropic API 限流（429）",
            status_code=429,
            retry_after=_retry_after(exc.response),
        )
    if isinstance(exc, anthropic.AuthenticationError | anthropic.PermissionDeniedError):
        return ProviderError(
            "auth", f"Anthropic API 拒絕認證（{exc.status_code}）", status_code=exc.status_code
        )
    if isinstance(exc, anthropic.APIStatusError):
        error_type = getattr(exc, "type", None) or "unknown"
        if exc.status_code >= 500:
            return ProviderError(
                "server",
                f"Anthropic API 伺服器錯誤（{exc.status_code} {error_type}）",
                status_code=exc.status_code,
            )
        return ProviderError(
            "bad_request",
            f"Anthropic API 拒絕請求（{exc.status_code} {error_type}）",
            status_code=exc.status_code,
        )
    if isinstance(exc, anthropic.APIConnectionError):
        return ProviderError("server", "無法連線到 Anthropic API")
    return ProviderError("server", f"Anthropic API 呼叫失敗（{type(exc).__name__}）")


class AnthropicProvider:
    name = "anthropic"
    implemented = True

    def __init__(self, api_key: str | None, *, base_url: str | None = None) -> None:
        self._client: anthropic.AsyncAnthropic | None = None
        if api_key:
            self._client = anthropic.AsyncAnthropic(
                api_key=api_key, base_url=base_url, max_retries=0
            )

    @property
    def configured(self) -> bool:
        return self._client is not None

    def _require_client(self) -> anthropic.AsyncAnthropic:
        if self._client is None:
            raise ProviderError("auth", "Anthropic API key 未設定")
        return self._client

    async def complete(self, request: GatewayRequest, *, timeout: float) -> ProviderResponse:
        client = self._require_client()
        try:
            message = await client.messages.create(**build_params(request), timeout=timeout)
        except anthropic.AnthropicError as exc:
            raise translate_error(exc) from None
        return convert_message(message)

    async def stream(
        self, request: GatewayRequest, *, timeout: float
    ) -> AsyncIterator[ProviderStreamEvent]:
        client = self._require_client()
        try:
            async with client.messages.stream(**build_params(request), timeout=timeout) as stream:
                async for event in stream:
                    if event.type == "text":
                        yield TextDelta(text=event.text)
                final = await stream.get_final_message()
        except anthropic.AnthropicError as exc:
            raise translate_error(exc) from None
        yield ProviderStreamDone(response=convert_message(final))

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.close()
