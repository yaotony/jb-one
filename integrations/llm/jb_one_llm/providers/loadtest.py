"""壓力測試與本機演練用的假 Provider（#50）：不連任何外部服務，回應固定、延遲可調。

只在 `AI_FAKE_PROVIDER=true` 且 `APP_ENV` 不是 production 時由 `build_gateway` 組裝
（`GatewaySettings` 的驗證會擋掉 production）。它對 Gateway 而言就是名為 `anthropic` 的 Provider，
所以呼叫、用量、成本、熔斷、日誌都照正常流程記錄。

回應規則：
- 請求帶工具時，呼叫該工具（`tool_choice` 指定的，否則第一個在 `tool_inputs` 裡有輸入的工具）；
  沒有可用的工具輸入時退回純文字。
- 沒帶工具就回固定文字。
- 每次呼叫先睡 `delay_seconds` 模擬模型延遲；用量固定（見 `INPUT_TOKENS`、`OUTPUT_TOKENS`），
  讓壓測的成本可預期、不會吃光每月預算。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Mapping
from typing import Any

from jb_one_llm.types import (
    GatewayRequest,
    OutputBlock,
    ProviderResponse,
    ProviderStreamDone,
    ProviderStreamEvent,
    TextBlock,
    TextDelta,
    ToolUseBlock,
    Usage,
)

INPUT_TOKENS = 100
OUTPUT_TOKENS = 200
DEFAULT_TEXT = "壓力測試假回應"


class LoadTestProvider:
    name = "anthropic"
    implemented = True

    def __init__(
        self,
        *,
        delay_seconds: float = 1.0,
        text: str = DEFAULT_TEXT,
        tool_inputs: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> None:
        self._delay = delay_seconds
        self._text = text
        self._tool_inputs = {name: dict(value) for name, value in (tool_inputs or {}).items()}

    @property
    def configured(self) -> bool:
        return True

    def _tool_name(self, request: GatewayRequest) -> str | None:
        available = {tool.name for tool in request.tools}
        choice = request.tool_choice
        if choice is not None and choice.type == "tool" and choice.name in self._tool_inputs:
            return choice.name if choice.name in available else None
        return next(
            (tool.name for tool in request.tools if tool.name in self._tool_inputs),
            None,
        )

    def _response(self, request: GatewayRequest) -> ProviderResponse:
        content: list[OutputBlock] = []
        tool = self._tool_name(request)
        if tool is None:
            content.append(TextBlock(text=self._text))
        else:
            content.append(
                ToolUseBlock(
                    id=f"toolu_loadtest_{uuid.uuid4().hex[:12]}",
                    name=tool,
                    input=dict(self._tool_inputs[tool]),
                )
            )
        return ProviderResponse(
            model=request.model or "loadtest-model",
            content=content,
            usage=Usage(input_tokens=INPUT_TOKENS, output_tokens=OUTPUT_TOKENS),
            stop_reason="tool_use" if tool is not None else "end_turn",
        )

    async def complete(self, request: GatewayRequest, *, timeout: float) -> ProviderResponse:
        await asyncio.sleep(self._delay)
        return self._response(request)

    async def stream(
        self, request: GatewayRequest, *, timeout: float
    ) -> AsyncIterator[ProviderStreamEvent]:
        await asyncio.sleep(self._delay)
        response = self._response(request)
        for block in response.content:
            if isinstance(block, TextBlock):
                yield TextDelta(text=block.text)
        yield ProviderStreamDone(response=response)
