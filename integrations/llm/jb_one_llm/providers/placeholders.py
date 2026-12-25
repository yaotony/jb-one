"""預留的 Provider（ADR-0004、0014）：只有骨架，呼叫一律丟 NotImplementedError。

日後實作時，在 Gateway 註冊即可，Agent 不用改。
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from jb_one_llm.types import (
    EmbeddingRequest,
    GatewayRequest,
    ProviderEmbeddingResponse,
    ProviderResponse,
    ProviderStreamEvent,
)


class _NotImplementedProvider:
    name = "placeholder"
    implemented = False

    @property
    def configured(self) -> bool:
        return False

    async def complete(self, request: GatewayRequest, *, timeout: float) -> ProviderResponse:
        raise NotImplementedError(f"{self.name} provider 尚未實作（ADR-0014）")

    async def stream(
        self, request: GatewayRequest, *, timeout: float
    ) -> AsyncIterator[ProviderStreamEvent]:
        raise NotImplementedError(f"{self.name} provider 尚未實作（ADR-0014）")
        yield  # pragma: no cover - 讓這個方法成為 async generator


class OpenAIProvider(_NotImplementedProvider):
    name = "openai"


class LocalProvider(_NotImplementedProvider):
    """本地模型（ADR-0004：第一版不依賴本地 LLM）。"""

    name = "local"


class OpenAIEmbeddingProvider:
    """OpenAI embedding 的骨架（ADR-0015：第一版用 Voyage，OpenAI 留介面）。"""

    name = "openai"
    implemented = False

    @property
    def configured(self) -> bool:
        return False

    async def embed(
        self, request: EmbeddingRequest, *, timeout: float
    ) -> ProviderEmbeddingResponse:
        raise NotImplementedError("openai embedding provider 尚未實作（ADR-0015）")
