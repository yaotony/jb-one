"""AI Gateway `embed()` 與 Voyage／OpenAI embedding Provider（#70；不需要外部服務）。"""

from __future__ import annotations

import json
import math
from decimal import Decimal

import httpx
import pytest

from jb_one_llm import (
    BudgetExceededError,
    ProviderNotConfiguredError,
    ProviderNotImplementedError,
    ProviderRateLimitedError,
    ProviderRequestError,
    RequestMetadata,
    load_gateway_settings,
)
from jb_one_llm.errors import ProviderError
from jb_one_llm.gateway import build_gateway
from jb_one_llm.providers.placeholders import OpenAIEmbeddingProvider
from jb_one_llm.providers.voyage import VoyageProvider, build_payload, supports_output_dimension
from jb_one_llm.testing import (
    FakeEmbeddingProvider,
    FakeStep,
    InMemoryCallLogStore,
    InMemoryStateStore,
    deterministic_embedding,
    gateway_test_settings,
    make_test_gateway,
)
from jb_one_llm.types import EmbeddingRequest

VOYAGE_KEY = "pa-THIS-IS-A-TEST-VOYAGE-KEY-0123456789"


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def test_deterministic_embedding_is_stable_normalized_and_similarity_aware() -> None:
    first = deterministic_embedding("差旅住宿每晚上限 2500 元", 64)
    assert first == deterministic_embedding("差旅住宿每晚上限 2500 元", 64)
    assert len(first) == 64
    assert math.isclose(sum(v * v for v in first), 1.0, rel_tol=1e-9)
    near = deterministic_embedding("出差住宿每晚上限是多少", 64)
    far = deterministic_embedding("資訊設備借用流程與歸還", 64)
    assert _cosine(first, near) > _cosine(first, far)
    assert deterministic_embedding("", 8) == [1.0] + [0.0] * 7


async def test_embed_masks_text_records_embedding_call_without_raw_text() -> None:
    fake = FakeEmbeddingProvider()
    log = InMemoryCallLogStore()
    gateway = make_test_gateway(
        embedding_providers=[fake],
        call_log=log,
        settings=gateway_test_settings(ai_embedding_dimensions=32),
    )
    response = await gateway.embed(
        ["申請人身分證 A123456789，住宿上限 2500 元", "交通費實報實銷"],
        metadata=RequestMetadata(agent_code="A02"),
        input_type="document",
    )

    assert len(response.vectors) == 2 and all(len(v) == 32 for v in response.vectors)
    assert response.provider == "voyage" and response.model == "voyage-3.5"
    assert response.masked_hits == {"national_id": 1}
    assert response.dimensions == 32
    sent = fake.requests[0]
    assert sent.input_type == "document" and sent.dimensions == 32
    assert "A123456789" not in json.dumps(fake.texts, ensure_ascii=False)
    assert "[身分證]" in fake.texts[0]

    [record] = log.records
    assert record.call_type == "embedding"
    assert record.status == "succeeded" and record.output_tokens == 0
    assert record.input_tokens == response.usage.input_tokens > 0
    assert record.masked_hits == {"national_id": 1}
    assert record.agent_code == "A02"
    assert "A123456789" not in repr(record)
    assert record.cost_twd is not None and record.cost_twd >= 0


async def test_embed_cost_uses_embedding_price_table() -> None:
    fake = FakeEmbeddingProvider()
    log = InMemoryCallLogStore()
    settings = gateway_test_settings(
        ai_embedding_prices_json='{"voyage-3.5": {"input": 1000000, "output": 0}}',
        usd_twd_rate=Decimal(1),
    )
    gateway = make_test_gateway(embedding_providers=[fake], call_log=log, settings=settings)
    response = await gateway.embed(["abcd"])
    # 假 Provider：每段 max(1, len//2) token；1 token × 1,000,000 USD／百萬 token × 匯率 1
    assert response.usage.input_tokens == 2
    assert response.cost_twd == Decimal("2.0000")


async def test_embed_retries_rate_limit_then_succeeds() -> None:
    fake = FakeEmbeddingProvider([FakeStep.error(429), FakeStep.error(503)])
    log = InMemoryCallLogStore()
    gateway = make_test_gateway(embedding_providers=[fake], call_log=log)
    response = await gateway.embed(["文字"])
    assert fake.calls == 3
    assert log.records[0].attempts == 3
    assert len(response.vectors) == 1


async def test_embed_rate_limit_exhausted_records_failure() -> None:
    fake = FakeEmbeddingProvider([FakeStep.error(429)] * 10)
    log = InMemoryCallLogStore()
    gateway = make_test_gateway(
        embedding_providers=[fake], call_log=log, settings=gateway_test_settings(ai_max_retries=1)
    )
    with pytest.raises(ProviderRateLimitedError):
        await gateway.embed(["文字"])
    [record] = log.records
    assert record.status == "failed" and record.call_type == "embedding"
    assert record.error_code == "AI_PROVIDER_RATE_LIMITED"


async def test_embed_rejects_dimension_mismatch_without_retry() -> None:
    fake = FakeEmbeddingProvider(dimensions=8)
    gateway = make_test_gateway(
        embedding_providers=[fake], settings=gateway_test_settings(ai_embedding_dimensions=16)
    )
    with pytest.raises(ProviderRequestError, match="AI_EMBEDDING_DIMENSIONS=16"):
        await gateway.embed(["文字"])
    assert fake.calls == 1


async def test_embed_checks_provider_batch_and_budget() -> None:
    not_configured = make_test_gateway(
        embedding_providers=[FakeEmbeddingProvider(is_configured=False)]
    )
    with pytest.raises(ProviderNotConfiguredError):
        await not_configured.embed(["文字"])

    openai = make_test_gateway(
        embedding_providers=[OpenAIEmbeddingProvider()],
        settings=gateway_test_settings(ai_embedding_provider="openai"),
    )
    with pytest.raises(ProviderNotImplementedError):
        await openai.embed(["文字"])

    small = make_test_gateway(settings=gateway_test_settings(ai_embedding_max_batch=2))
    with pytest.raises(ProviderRequestError):
        await small.embed(["a", "b", "c"])
    with pytest.raises(ProviderRequestError):
        await small.embed([])

    log = InMemoryCallLogStore()
    log.baseline = log.baseline.__class__(cost_twd=Decimal(999999))
    broke = make_test_gateway(call_log=log)
    with pytest.raises(BudgetExceededError):
        await broke.embed(["文字"])


async def test_build_gateway_registers_voyage_and_openai_skeleton() -> None:
    gateway = build_gateway(
        load_gateway_settings(anthropic_api_key="", voyage_api_key=VOYAGE_KEY),
        state=InMemoryStateStore(),
        call_log=InMemoryCallLogStore(),
    )
    status = gateway.embedding_status()
    assert status.name == "voyage" and status.configured and status.dimensions == 1024
    assert gateway.embedding_provider("openai") is not None
    assert not gateway.embedding_provider("openai").implemented  # type: ignore[union-attr]
    # embedding 供應商不出現在對話 Provider 清單（Agent 管理頁）
    assert "voyage" not in {p.name for p in await gateway.provider_statuses()}
    assert VOYAGE_KEY not in repr(load_gateway_settings(voyage_api_key=VOYAGE_KEY))
    await gateway.aclose()


def test_embedding_settings_validation() -> None:
    from jb_one_llm import GatewayConfigurationError

    with pytest.raises(GatewayConfigurationError, match="AI_EMBEDDING_DIMENSIONS"):
        load_gateway_settings(ai_embedding_dimensions=4096)
    with pytest.raises(GatewayConfigurationError, match="AI_EMBEDDING_PROVIDER"):
        load_gateway_settings(ai_embedding_provider="cohere")
    assert load_gateway_settings(ai_embedding_prices_json="").ai_embedding_prices_json


# ---- Voyage HTTP ----


def _voyage(handler: httpx.MockTransport) -> VoyageProvider:
    return VoyageProvider(VOYAGE_KEY, base_url="https://voyage.test", transport=handler)


def _request(model: str = "voyage-3.5", **kwargs: object) -> EmbeddingRequest:
    return EmbeddingRequest(model=model, texts=["甲", "乙"], dimensions=4, **kwargs)


async def test_voyage_posts_payload_and_orders_by_index() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 1, "embedding": [0.0, 1.0, 0.0, 0.0]},
                    {"index": 0, "embedding": [1.0, 0.0, 0.0, 0.0]},
                ],
                "model": "voyage-3.5",
                "usage": {"total_tokens": 7},
            },
        )

    provider = _voyage(httpx.MockTransport(handle))
    result = await provider.embed(_request(input_type="query"), timeout=5)
    await provider.aclose()

    assert result.vectors == [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0]]
    assert result.usage.input_tokens == 7
    [request] = seen
    assert request.url == "https://voyage.test/v1/embeddings"
    assert request.headers["authorization"] == f"Bearer {VOYAGE_KEY}"
    body = json.loads(request.content)
    assert body == {
        "input": ["甲", "乙"],
        "model": "voyage-3.5",
        "truncation": True,
        "input_type": "query",
        "output_dimension": 4,
    }


def test_voyage_output_dimension_only_for_flexible_models() -> None:
    assert supports_output_dimension("voyage-3-large")
    assert not supports_output_dimension("voyage-3")
    assert "output_dimension" not in build_payload(_request(model="voyage-3"))


@pytest.mark.parametrize(
    ("status", "kind"),
    [(429, "rate_limit"), (401, "auth"), (503, "server"), (400, "bad_request")],
)
async def test_voyage_translates_http_errors_without_leaking_key(status: int, kind: str) -> None:
    provider = _voyage(
        httpx.MockTransport(lambda _: httpx.Response(status, headers={"retry-after": "3"}))
    )
    with pytest.raises(ProviderError) as info:
        await provider.embed(_request(), timeout=5)
    assert info.value.kind == kind
    assert VOYAGE_KEY not in str(info.value)
    if status == 429:
        assert info.value.retry_after == 3.0


async def test_voyage_timeout_bad_json_and_missing_key() -> None:
    def timeout(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    with pytest.raises(ProviderError) as info:
        await _voyage(httpx.MockTransport(timeout)).embed(_request(), timeout=5)
    assert info.value.kind == "timeout"

    wrong = _voyage(httpx.MockTransport(lambda _: httpx.Response(200, json={"data": []})))
    with pytest.raises(ProviderError, match="數量"):
        await wrong.embed(_request(), timeout=5)

    unset = VoyageProvider(None)
    assert not unset.configured
    with pytest.raises(ProviderError) as missing:
        await unset.embed(_request(), timeout=5)
    assert missing.value.kind == "auth"
