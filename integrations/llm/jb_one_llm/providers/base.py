"""Provider 介面：每家模型供應商一個實作。Gateway 以外的程式不直接使用 Provider。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol, runtime_checkable

from jb_one_llm.types import GatewayRequest, ProviderResponse, ProviderStreamEvent


@runtime_checkable
class Provider(Protocol):
    """`request.model` 已由 Gateway 填好、內容已遮罩。

    失敗時一律丟 `jb_one_llm.errors.ProviderError`（Gateway 依 `kind` 決定重試與熔斷），
    不可把供應商 SDK 的例外直接往外丟，也不可在訊息裡放 API key。
    Provider 自己不做重試（重試、逾時策略、熔斷統一在 Gateway）。
    """

    name: str
    implemented: bool

    @property
    def configured(self) -> bool: ...

    async def complete(self, request: GatewayRequest, *, timeout: float) -> ProviderResponse: ...

    def stream(
        self, request: GatewayRequest, *, timeout: float
    ) -> AsyncIterator[ProviderStreamEvent]: ...
