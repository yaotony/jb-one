"""Voyage AI embedding Provider（P6-f，#70；ADR-0015）。

- Anthropic 沒有 embedding API，官方文件推薦 Voyage AI；用 HTTP API（httpx），不加 SDK。
- `POST {base_url}/v1/embeddings`：`{"input": [...], "model", "input_type", "output_dimension"}`。
- 只有支援可變維度的模型（voyage-3.5、voyage-3-large、voyage-code-3、voyage-4 系列）才送
  `output_dimension`；其他模型用供應商預設維度，由 Gateway 檢查回傳維度是否和設定一致。
- 重試、逾時策略、熔斷統一在 Gateway；這裡只把 HTTP 錯誤轉成 `ProviderError`，
  訊息只放狀態碼，不放請求內容或 key。
"""

from __future__ import annotations

from typing import Any

import httpx

from jb_one_llm.errors import ProviderError
from jb_one_llm.types import EmbeddingRequest, ProviderEmbeddingResponse, Usage

DEFAULT_VOYAGE_BASE_URL = "https://api.voyageai.com"
_FLEXIBLE_DIMENSION_PREFIXES = ("voyage-3.5", "voyage-3-large", "voyage-code-3", "voyage-4")


def supports_output_dimension(model: str) -> bool:
    return model.startswith(_FLEXIBLE_DIMENSION_PREFIXES)


def build_payload(request: EmbeddingRequest) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "input": list(request.texts),
        "model": request.model,
        "truncation": True,
    }
    if request.input_type is not None:
        payload["input_type"] = request.input_type
    if supports_output_dimension(request.model):
        payload["output_dimension"] = request.dimensions
    return payload


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after")
    try:
        return None if value is None else float(value)
    except ValueError:
        return None


def translate_status(response: httpx.Response) -> ProviderError:
    code = response.status_code
    if code == 429:
        return ProviderError(
            "rate_limit",
            "Voyage API 限流（429）",
            status_code=429,
            retry_after=_retry_after(response),
        )
    if code in (401, 403):
        return ProviderError("auth", f"Voyage API 拒絕認證（{code}）", status_code=code)
    if code >= 500:
        return ProviderError("server", f"Voyage API 伺服器錯誤（{code}）", status_code=code)
    return ProviderError("bad_request", f"Voyage API 拒絕請求（{code}）", status_code=code)


def parse_response(data: Any, expected: int) -> ProviderEmbeddingResponse:
    """回應 → `ProviderEmbeddingResponse`；依 `index` 排回輸入順序，格式不對丟 `ProviderError`。"""
    try:
        items = sorted(data["data"], key=lambda item: int(item["index"]))
        vectors = [[float(value) for value in item["embedding"]] for item in items]
        usage = data.get("usage") or {}
        tokens = int(usage.get("total_tokens", 0) or 0)
        model = str(data.get("model") or "")
    except (KeyError, TypeError, ValueError) as exc:
        raise ProviderError("server", "Voyage API 回應格式不正確") from exc
    if len(vectors) != expected:
        raise ProviderError("server", "Voyage API 回傳的向量數量和輸入不一致")
    return ProviderEmbeddingResponse(
        model=model, vectors=vectors, usage=Usage(input_tokens=tokens, output_tokens=0)
    )


class VoyageProvider:
    name = "voyage"
    implemented = True

    def __init__(
        self,
        api_key: str | None,
        *,
        base_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_key = api_key or None
        self._base_url = (base_url or DEFAULT_VOYAGE_BASE_URL).rstrip("/")
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    @property
    def configured(self) -> bool:
        return self._api_key is not None

    def _require_client(self) -> httpx.AsyncClient:
        if self._api_key is None:
            raise ProviderError("auth", "Voyage API key 未設定")
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                headers={"Authorization": f"Bearer {self._api_key}"},
                transport=self._transport,
            )
        return self._client

    async def embed(
        self, request: EmbeddingRequest, *, timeout: float
    ) -> ProviderEmbeddingResponse:
        client = self._require_client()
        try:
            response = await client.post(
                "/v1/embeddings", json=build_payload(request), timeout=timeout
            )
        except httpx.TimeoutException:
            raise ProviderError("timeout", "Voyage API 逾時") from None
        except httpx.HTTPError as exc:
            raise ProviderError(
                "server", f"無法連線到 Voyage API（{type(exc).__name__}）"
            ) from None
        if response.status_code >= 400:
            raise translate_status(response)
        try:
            data = response.json()
        except ValueError:
            raise ProviderError("server", "Voyage API 回應不是 JSON") from None
        return parse_response(data, len(request.texts))

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None
