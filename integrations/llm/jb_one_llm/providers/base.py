"""Provider 介面：每家模型供應商一個實作。Gateway 以外的程式不直接使用 Provider。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol, runtime_checkable

from jb_one_llm.types import (
    EmbeddingRequest,
    GatewayRequest,
    ProviderEmbeddingResponse,
    ProviderResponse,
    ProviderStreamEvent,
)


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


@runtime_checkable
class EmbeddingProvider(Protocol):
    """產生向量的 Provider（P6-f，#70；ADR-0018）。

    和對話用的 `Provider` 分開註冊：Anthropic 沒有 embedding，第一版用 Voyage AI，
    對話模型清單（Agent 管理頁、`agents.model_provider`）不會出現 embedding 供應商。
    規則與 `Provider` 相同：`request.texts` 已由 Gateway 遮罩；失敗一律丟 `ProviderError`；
    不自己重試；訊息不可含 API key 或文字內容。
    """

    name: str
    implemented: bool

    @property
    def configured(self) -> bool: ...

    async def embed(
        self, request: EmbeddingRequest, *, timeout: float
    ) -> ProviderEmbeddingResponse: ...
