"""AI Gateway `embed()` 與 Voyage／OpenAI embedding Provider（#70；不需要外部服務）。"""

from __future__ import annotations

import json
import math
from decimal import Decimal

import httpx
import pytest

from jb_one_llm import (
    AIGateway,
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
from jb_one_llm.providers.openai_embedding import OpenAIEmbeddingProvider, supports_dimensions
from jb_one_llm.providers.openai_embedding import build_payload as openai_payload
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

OPENAI_KEY = "sk-THIS-IS-A-TEST-OPENAI-KEY-0123456789"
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
    with pytest.raises(ProviderNotConfiguredError):
        await openai.embed(["文字"])

    unregistered = make_test_gateway(
        embedding_providers=[], settings=gateway_test_settings(ai_embedding_provider="openai")
    )
    with pytest.raises(ProviderNotImplementedError):
        await unregistered.embed(["文字"])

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


async def test_build_gateway_registers_voyage_and_openai() -> None:
    gateway = build_gateway(
        load_gateway_settings(anthropic_api_key="", voyage_api_key=VOYAGE_KEY),
        state=InMemoryStateStore(),
        call_log=InMemoryCallLogStore(),
    )
    status = gateway.embedding_status()
    assert status.name == "voyage" and status.configured and status.dimensions == 1024
    openai = gateway.embedding_provider("openai")
    assert openai is not None and openai.implemented and not openai.configured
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


# ---- OpenAI（#115）----


def _openai(handler: httpx.MockTransport, key: str | None = OPENAI_KEY) -> OpenAIEmbeddingProvider:
    return OpenAIEmbeddingProvider(key, base_url="https://openai.test", transport=handler)


def _openai_ok(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    dims = body.get("dimensions", 4)
    items = [
        {"object": "embedding", "index": i, "embedding": deterministic_embedding(t, dims)}
        for i, t in enumerate(body["input"])
    ]
    return httpx.Response(
        200,
        json={
            "data": list(reversed(items)),
            "model": body["model"],
            "usage": {"prompt_tokens": 9, "total_tokens": 9},
        },
    )


def _openai_gateway(
    provider: OpenAIEmbeddingProvider, log: InMemoryCallLogStore | None = None, **settings: object
) -> AIGateway:
    values: dict[str, object] = {
        "ai_embedding_provider": "openai",
        "ai_embedding_dimensions": 4,
        "openai_api_key": OPENAI_KEY,
    }
    values.update(settings)
    return make_test_gateway(
        embedding_providers=[provider],
        call_log=log,
        settings=gateway_test_settings(**values),
    )


async def test_openai_posts_payload_and_orders_by_index() -> None:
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
                "model": "text-embedding-3-small",
                "usage": {"prompt_tokens": 7, "total_tokens": 7},
            },
        )

    provider = _openai(httpx.MockTransport(handle))
    result = await provider.embed(_request(model="text-embedding-3-small"), timeout=5)
    await provider.aclose()

    assert result.vectors == [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0]]
    assert result.usage.input_tokens == 7 and result.usage.output_tokens == 0
    [request] = seen
    assert request.url == "https://openai.test/v1/embeddings"
    assert request.headers["authorization"] == f"Bearer {OPENAI_KEY}"
    assert json.loads(request.content) == {
        "model": "text-embedding-3-small",
        "input": ["甲", "乙"],
        "dimensions": 4,
        "encoding_format": "float",
    }


def test_openai_default_base_url_and_dimensions_only_for_text_embedding_3() -> None:
    assert supports_dimensions("text-embedding-3-large")
    assert not supports_dimensions("text-embedding-ada-002")
    assert "dimensions" not in openai_payload(_request(model="text-embedding-ada-002"))
    assert openai_payload(_request(model="text-embedding-3-small"))["dimensions"] == 4
    assert OpenAIEmbeddingProvider(OPENAI_KEY)._base_url == "https://api.openai.com"


@pytest.mark.parametrize(
    ("status", "kind"),
    [(429, "rate_limit"), (401, "auth"), (403, "auth"), (503, "server"), (400, "bad_request")],
)
async def test_openai_translates_http_errors_without_leaking_key(status: int, kind: str) -> None:
    provider = _openai(
        httpx.MockTransport(lambda _: httpx.Response(status, headers={"retry-after": "3"}))
    )
    with pytest.raises(ProviderError) as info:
        await provider.embed(_request(model="text-embedding-3-small"), timeout=5)
    assert info.value.kind == kind
    assert OPENAI_KEY not in str(info.value)
    if status == 429:
        assert info.value.retry_after == 3.0


async def test_openai_timeout_wrong_count_and_missing_key() -> None:
    def timeout(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    with pytest.raises(ProviderError) as info:
        await _openai(httpx.MockTransport(timeout)).embed(_request(), timeout=5)
    assert info.value.kind == "timeout"

    wrong = _openai(httpx.MockTransport(lambda _: httpx.Response(200, json={"data": []})))
    with pytest.raises(ProviderError, match="數量"):
        await wrong.embed(_request(), timeout=5)

    unset = OpenAIEmbeddingProvider(None)
    assert not unset.configured
    with pytest.raises(ProviderError) as missing:
        await unset.embed(_request(), timeout=5)
    assert missing.value.kind == "auth"


async def test_openai_gateway_masks_records_usage_and_cost() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _openai_ok(request)

    log = InMemoryCallLogStore()
    provider = _openai(httpx.MockTransport(handle))
    gateway = _openai_gateway(
        provider,
        log,
        ai_embedding_prices_json='{"text-embedding-3-small": {"input": 1000000, "output": 0}}',
        usd_twd_rate=Decimal(1),
    )
    response = await gateway.embed(["申請人身分證 A123456789，住宿上限 2500 元", "交通費實報實銷"])

    assert response.provider == "openai" and response.model == "text-embedding-3-small"
    assert len(response.vectors) == 2 and all(len(v) == 4 for v in response.vectors)
    # 回應 data 是倒序，Gateway 仍要照輸入順序
    assert response.vectors[1] == deterministic_embedding("交通費實報實銷", 4)
    assert response.usage.input_tokens == 9
    assert response.cost_twd == Decimal("9.0000")
    body = json.loads(seen[0].content)
    assert "A123456789" not in json.dumps(body, ensure_ascii=False)
    assert "[身分證]" in body["input"][0]
    assert body["dimensions"] == 4 and body["encoding_format"] == "float"
    [record] = log.records
    assert record.provider == "openai" and record.call_type == "embedding"
    assert record.status == "succeeded" and record.cost_twd == Decimal("9.0000")
    assert "A123456789" not in repr(record)


def test_embedding_default_prices_include_openai_and_can_be_overridden() -> None:
    from jb_one_llm.pricing import PriceTable, parse_prices
    from jb_one_llm.types import Usage

    settings = load_gateway_settings()
    table = PriceTable(parse_prices(settings.ai_embedding_prices_json), Decimal(1))
    assert table.cost_twd(
        "text-embedding-3-small", Usage(input_tokens=1_000_000, output_tokens=0)
    ) == Decimal("0.0200")
    assert table.cost_twd(
        "text-embedding-3-large", Usage(input_tokens=1_000_000, output_tokens=0)
    ) == Decimal("0.1300")
    custom = load_gateway_settings(
        ai_embedding_prices_json='{"text-embedding-3-small": {"input": 5, "output": 0}}'
    )
    assert "5" in custom.ai_embedding_prices_json


async def test_openai_rejected_401_maps_to_provider_rejected_without_key() -> None:
    provider = _openai(httpx.MockTransport(lambda _: httpx.Response(401, json={"error": "bad"})))
    gateway = _openai_gateway(provider)
    with pytest.raises(ProviderRequestError) as info:
        await gateway.embed(["文字"])
    assert info.value.code == "AI_PROVIDER_REJECTED"
    assert OPENAI_KEY not in str(info.value)


async def test_openai_rate_limit_retries_then_succeeds() -> None:
    calls = {"n": 0}

    def handle(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"retry-after": "0"})
        return _openai_ok(request)

    log = InMemoryCallLogStore()
    gateway = _openai_gateway(_openai(httpx.MockTransport(handle)), log)
    response = await gateway.embed(["文字"])
    assert len(response.vectors) == 1 and calls["n"] == 2
    assert log.records[0].status == "succeeded" and log.records[0].attempts == 2


async def test_openai_dimension_mismatch_is_failed_without_retry() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "data": [{"index": 0, "embedding": [0.1] * 7}],
                "model": body["model"],
                "usage": {"prompt_tokens": 1, "total_tokens": 1},
            },
        )

    log = InMemoryCallLogStore()
    gateway = _openai_gateway(_openai(httpx.MockTransport(handle)), log)
    with pytest.raises(ProviderRequestError):
        await gateway.embed(["文字"])
    [record] = log.records
    assert record.status == "failed" and record.attempts == 1


async def test_openai_ada_002_sends_no_dimensions_and_fails_dimension_check() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "data": [{"index": 0, "embedding": [0.1] * 1536}],
                "model": "text-embedding-ada-002",
                "usage": {"prompt_tokens": 1, "total_tokens": 1},
            },
        )

    log = InMemoryCallLogStore()
    gateway = _openai_gateway(
        _openai(httpx.MockTransport(handle)),
        log,
        ai_embedding_model="text-embedding-ada-002",
        ai_embedding_dimensions=1024,
    )
    with pytest.raises(ProviderRequestError):
        await gateway.embed(["文字"])
    assert "dimensions" not in json.loads(seen[0].content)
    assert log.records[0].status == "failed"


async def test_build_gateway_embedding_status_shows_openai() -> None:
    settings = load_gateway_settings(
        anthropic_api_key="", ai_embedding_provider="openai", openai_api_key=OPENAI_KEY
    )
    assert settings.ai_embedding_model == "text-embedding-3-small"
    assert OPENAI_KEY not in repr(settings)
    gateway = build_gateway(settings, state=InMemoryStateStore(), call_log=InMemoryCallLogStore())
    status = gateway.embedding_status()
    assert status.name == "openai" and status.implemented and status.configured
    assert status.model == "text-embedding-3-small" and status.dimensions == 1024
    unset = build_gateway(
        load_gateway_settings(
            anthropic_api_key="", ai_embedding_provider="openai", openai_api_key=""
        ),
        state=InMemoryStateStore(),
        call_log=InMemoryCallLogStore(),
    )
    assert not unset.embedding_status().configured
    await gateway.aclose()
    await unset.aclose()


def test_embedding_model_default_depends_on_provider() -> None:
    assert load_gateway_settings().ai_embedding_model == "voyage-3.5"
    assert (
        load_gateway_settings(ai_embedding_provider="openai").ai_embedding_model
        == "text-embedding-3-small"
    )
    assert (
        load_gateway_settings(
            ai_embedding_provider="openai", ai_embedding_model="text-embedding-3-large"
        ).ai_embedding_model
        == "text-embedding-3-large"
    )
    assert load_gateway_settings(ai_embedding_model="  ").ai_embedding_model == "voyage-3.5"
