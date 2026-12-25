"""測試用的假 Provider 與記憶體儲存（後續 Agent 與 api 測試共用；CI 不連真模型）。

FakeProvider 依序消耗「腳本」裡的步驟，用完後重複 `default`：

    fake = FakeProvider([
        FakeStep.error(429), FakeStep.error(429),          # 兩次限流
        FakeStep.reply("OK", input_tokens=12, output_tokens=3),
    ])
    gateway = make_test_gateway(providers=[fake])

步驟種類：`reply`（文字＋可選 tool_calls）、`error`（429、5xx、4xx）、`timeout`（丟逾時）、
`delay`（先睡再回覆，用來觸發 Gateway 的逾時）。`fake.requests` 留下每次收到的（已遮罩）請求。

注入 api：`app.state.ai_gateway.set_provider(fake)`（見 apps/api/tests/test_ai_api.py）。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from jb_one_llm.errors import ProviderError
from jb_one_llm.gateway import AIGateway
from jb_one_llm.settings import GatewaySettings
from jb_one_llm.store import LlmCallRecord, MonthlyUsage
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

StepKind = Literal["reply", "error", "timeout"]


@dataclass(frozen=True)
class FakeStep:
    kind: StepKind
    text: str = ""
    tool_calls: tuple[tuple[str, str, dict[str, Any]], ...] = ()
    input_tokens: int = 10
    output_tokens: int = 5
    status_code: int = 500
    retry_after: float | None = None
    delay_seconds: float = 0.0
    stop_reason: str = "end_turn"

    @classmethod
    def reply(
        cls,
        text: str = "OK",
        *,
        tool_calls: Iterable[tuple[str, str, dict[str, Any]]] = (),
        input_tokens: int = 10,
        output_tokens: int = 5,
        delay_seconds: float = 0.0,
    ) -> FakeStep:
        """`tool_calls`：(id, name, input) 的序列。"""
        calls = tuple(tool_calls)
        return cls(
            "reply",
            text=text,
            tool_calls=calls,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            delay_seconds=delay_seconds,
            stop_reason="tool_use" if calls else "end_turn",
        )

    @classmethod
    def error(cls, status_code: int, *, retry_after: float | None = None) -> FakeStep:
        return cls("error", status_code=status_code, retry_after=retry_after)

    @classmethod
    def timeout(cls) -> FakeStep:
        return cls("timeout")

    @classmethod
    def delay(cls, seconds: float, text: str = "OK") -> FakeStep:
        return cls.reply(text, delay_seconds=seconds)


def _error_for(step: FakeStep) -> ProviderError:
    code = step.status_code
    if code == 429:
        return ProviderError(
            "rate_limit", "假 Provider：429", status_code=429, retry_after=step.retry_after
        )
    if code >= 500:
        return ProviderError("server", f"假 Provider：{code}", status_code=code)
    if code in (401, 403):
        return ProviderError("auth", f"假 Provider：{code}", status_code=code)
    return ProviderError("bad_request", f"假 Provider：{code}", status_code=code)


@dataclass
class FakeProvider:
    script: list[FakeStep] = field(default_factory=list)
    default: FakeStep = field(default_factory=FakeStep.reply)
    name: str = "anthropic"
    implemented: bool = True
    is_configured: bool = True
    requests: list[GatewayRequest] = field(default_factory=list)
    timeouts: list[float] = field(default_factory=list)

    @property
    def configured(self) -> bool:
        return self.is_configured

    @property
    def calls(self) -> int:
        return len(self.requests)

    def _next(self) -> FakeStep:
        return self.script.pop(0) if self.script else self.default

    def _response(self, request: GatewayRequest, step: FakeStep) -> ProviderResponse:
        content: list[OutputBlock] = []
        if step.text:
            content.append(TextBlock(text=step.text))
        content.extend(ToolUseBlock(id=i, name=n, input=dict(a)) for i, n, a in step.tool_calls)
        return ProviderResponse(
            model=request.model or "fake-model",
            content=content,
            usage=Usage(input_tokens=step.input_tokens, output_tokens=step.output_tokens),
            stop_reason=step.stop_reason,
        )

    async def _run(self, request: GatewayRequest, timeout: float) -> FakeStep:
        self.requests.append(request)
        self.timeouts.append(timeout)
        step = self._next()
        if step.kind == "error":
            raise _error_for(step)
        if step.kind == "timeout":
            raise ProviderError("timeout", "假 Provider：逾時")
        if step.delay_seconds:
            await asyncio.sleep(step.delay_seconds)
        return step

    async def complete(self, request: GatewayRequest, *, timeout: float) -> ProviderResponse:
        step = await self._run(request, timeout)
        return self._response(request, step)

    async def stream(
        self, request: GatewayRequest, *, timeout: float
    ) -> AsyncIterator[ProviderStreamEvent]:
        step = await self._run(request, timeout)
        # 每兩個字一段，模擬逐字輸出
        for index in range(0, len(step.text), 2):
            yield TextDelta(text=step.text[index : index + 2])
        yield ProviderStreamDone(response=self._response(request, step))


class InMemoryStateStore:
    """`StateStore` 的記憶體實作（支援 TTL）。"""

    def __init__(self, now: Callable[[], float] = time.monotonic) -> None:
        self._data: dict[str, tuple[str, float | None]] = {}
        self._now = now

    def _alive(self, key: str) -> tuple[str, float | None] | None:
        item = self._data.get(key)
        if item is None:
            return None
        if item[1] is not None and item[1] <= self._now():
            del self._data[key]
            return None
        return item

    async def get(self, key: str) -> str | None:
        item = self._alive(key)
        return None if item is None else item[0]

    async def set(self, key: str, value: str, *, ttl_seconds: int | None = None) -> None:
        expires = None if ttl_seconds is None else self._now() + ttl_seconds
        self._data[key] = (value, expires)

    async def incr(self, key: str) -> int:
        item = self._alive(key)
        value = (int(item[0]) if item else 0) + 1
        self._data[key] = (str(value), item[1] if item else None)
        return value

    async def delete(self, *keys: str) -> None:
        for key in keys:
            self._data.pop(key, None)

    async def ttl(self, key: str) -> int:
        item = self._alive(key)
        if item is None:
            return -2
        if item[1] is None:
            return -1
        return max(int(item[1] - self._now()), 0)


class InMemoryCallLogStore:
    """`CallLogStore` 的記憶體實作；`records` 可直接斷言。"""

    def __init__(self) -> None:
        self.records: list[LlmCallRecord] = []
        self.baseline = MonthlyUsage()

    async def record(self, record: LlmCallRecord) -> None:
        self.records.append(record)

    async def monthly_usage(self, month_start: datetime) -> MonthlyUsage:
        priced = [r.cost_twd for r in self.records if r.cost_twd is not None]
        return MonthlyUsage(
            calls=self.baseline.calls + len(self.records),
            input_tokens=self.baseline.input_tokens + sum(r.input_tokens for r in self.records),
            output_tokens=self.baseline.output_tokens + sum(r.output_tokens for r in self.records),
            cost_twd=self.baseline.cost_twd + sum(priced, Decimal(0)),
            unpriced_calls=self.baseline.unpriced_calls
            + sum(1 for r in self.records if r.cost_twd is None and r.status == "succeeded"),
        )


async def _no_sleep(_: float) -> None:
    return None


def gateway_test_settings(**overrides: object) -> GatewaySettings:
    """測試用設定：不讀環境變數裡的 key、重試不等待。"""
    values: dict[str, object] = {
        "anthropic_api_key": None,
        "ai_retry_base_delay_seconds": 0.0,
        "ai_retry_max_delay_seconds": 0.0,
        "ai_request_timeout_seconds": 5.0,
        "ai_mask_extra_rules_json": "",
    }
    values.update(overrides)
    return GatewaySettings.model_validate(values)


def make_test_gateway(
    *,
    providers: list[Any] | None = None,
    settings: GatewaySettings | None = None,
    state: InMemoryStateStore | None = None,
    call_log: InMemoryCallLogStore | None = None,
    clock: Callable[[], datetime] | None = None,
    sleep: Callable[[float], Awaitable[None]] = _no_sleep,
) -> AIGateway:
    """全部用記憶體實作組出的 Gateway；預設注入一個總是回 "OK" 的 FakeProvider。"""
    return AIGateway(
        settings or gateway_test_settings(),
        state=state or InMemoryStateStore(),
        call_log=call_log or InMemoryCallLogStore(),
        providers=providers if providers is not None else [FakeProvider()],
        clock=clock,
        sleep=sleep,
    )
