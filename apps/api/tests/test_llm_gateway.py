"""AI Gateway 行為（假 Provider＋記憶體 store，不需要外部服務）。"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from jb_one_llm import (
    BudgetExceededError,
    CircuitOpenError,
    GatewayRequest,
    MaxTokensExceededError,
    Message,
    ProviderNotConfiguredError,
    ProviderNotImplementedError,
    ProviderRateLimitedError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    RequestMetadata,
    StreamDone,
    TextDelta,
    ToolChoice,
    ToolDefinition,
    load_gateway_settings,
)
from jb_one_llm.gateway import month_start_of
from jb_one_llm.providers.anthropic import build_params, convert_message, translate_error
from jb_one_llm.testing import (
    FakeProvider,
    FakeStep,
    InMemoryCallLogStore,
    InMemoryStateStore,
    gateway_test_settings,
    make_test_gateway,
)

SECRET_KEY = "sk-ant-api03-THIS-IS-A-TEST-SECRET-0123456789"


def _request(text: str = "你好", **kwargs: object) -> GatewayRequest:
    return GatewayRequest(messages=[Message(role="user", content=text)], **kwargs)


class _Sleeps:
    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


async def test_complete_returns_response_and_records_call_without_raw_text() -> None:
    fake = FakeProvider([FakeStep.reply("收到", input_tokens=1000, output_tokens=500)])
    log = InMemoryCallLogStore()
    gateway = make_test_gateway(providers=[fake], call_log=log)
    task_id, project_id = uuid.uuid4(), uuid.uuid4()

    response = await gateway.complete(
        _request(
            "我的身分證 A123456789，手機 0912345678",
            system="你是需求分析師",
            metadata=RequestMetadata(task_id=task_id, agent_code="A02", project_id=project_id),
        )
    )

    assert response.text == "收到"
    assert response.model == "claude-sonnet-5-5"
    assert response.usage.input_tokens == 1000
    # 1000 × $2/M + 500 × $10/M = $0.007 → × 32 = NT$0.224
    assert response.cost_twd == Decimal("0.2240")
    assert response.masked_hits == {"national_id": 1, "mobile": 1}

    sent = fake.requests[0].model_dump_json()
    assert "A123456789" not in sent
    assert "0912345678" not in sent
    assert "[身分證]" in sent

    (record,) = log.records
    assert record.status == "succeeded"
    assert record.provider == "anthropic"
    assert record.model == "claude-sonnet-5-5"
    assert (record.input_tokens, record.output_tokens) == (1000, 500)
    assert record.cost_twd == Decimal("0.2240")
    assert record.masked_hits == {"national_id": 1, "mobile": 1}
    assert len(record.masked_prompt_hash) == 64
    assert record.task_id == task_id
    assert record.project_id == project_id
    assert record.agent_code == "A02"
    assert record.attempts == 1
    assert record.latency_ms >= 0
    assert record.id == response.call_id
    assert "A123456789" not in repr(record)


async def test_tool_calls_are_returned() -> None:
    fake = FakeProvider(
        [FakeStep.reply("", tool_calls=[("tu_1", "save_document", {"title": "PRD"})])]
    )
    gateway = make_test_gateway(providers=[fake])
    tool = ToolDefinition(name="save_document", description="存文件", input_schema={})
    response = await gateway.complete(_request(tools=[tool]))
    assert response.stop_reason == "tool_use"
    assert [(c.id, c.name, c.input) for c in response.tool_calls] == [
        ("tu_1", "save_document", {"title": "PRD"})
    ]
    assert fake.requests[0].tools == [tool]


async def test_monthly_budget_exceeded_is_rejected_before_calling_provider() -> None:
    fake = FakeProvider()
    log = InMemoryCallLogStore()
    log.baseline = log.baseline.__class__(cost_twd=Decimal(3000))
    gateway = make_test_gateway(providers=[fake], call_log=log)
    with pytest.raises(BudgetExceededError) as info:
        await gateway.complete(_request())
    assert info.value.code == "AI_BUDGET_EXCEEDED"
    assert info.value.http_status == 402
    assert "上限" in info.value.message
    assert fake.calls == 0
    assert log.records == []


async def test_task_budget_and_max_tokens_are_checked() -> None:
    fake = FakeProvider()
    gateway = make_test_gateway(
        providers=[fake], settings=gateway_test_settings(ai_max_tokens_per_call=1000)
    )
    with pytest.raises(MaxTokensExceededError):
        await gateway.complete(_request(max_tokens=1001))
    with pytest.raises(BudgetExceededError):
        await gateway.complete(
            _request(max_tokens=500, metadata=RequestMetadata(task_budget_remaining_tokens=100))
        )
    assert fake.calls == 0


async def test_rate_limited_twice_then_succeeds_with_exponential_backoff() -> None:
    fake = FakeProvider([FakeStep.error(429), FakeStep.error(429), FakeStep.reply("OK")])
    sleeps = _Sleeps()
    log = InMemoryCallLogStore()
    gateway = make_test_gateway(
        providers=[fake],
        call_log=log,
        sleep=sleeps,
        settings=gateway_test_settings(
            ai_retry_base_delay_seconds=1.0, ai_retry_max_delay_seconds=30.0
        ),
    )
    response = await gateway.complete(_request())
    assert response.text == "OK"
    assert fake.calls == 3
    assert sleeps.delays == [1.0, 2.0]
    assert log.records[0].attempts == 3
    assert log.records[0].status == "succeeded"


async def test_retry_after_header_is_respected() -> None:
    fake = FakeProvider([FakeStep.error(429, retry_after=7), FakeStep.reply()])
    sleeps = _Sleeps()
    gateway = make_test_gateway(
        providers=[fake],
        sleep=sleeps,
        settings=gateway_test_settings(
            ai_retry_base_delay_seconds=1.0, ai_retry_max_delay_seconds=30.0
        ),
    )
    await gateway.complete(_request())
    assert sleeps.delays == [7.0]


async def test_rate_limit_gives_up_after_max_retries() -> None:
    fake = FakeProvider(default=FakeStep.error(429))
    log = InMemoryCallLogStore()
    gateway = make_test_gateway(providers=[fake], call_log=log)
    with pytest.raises(ProviderRateLimitedError):
        await gateway.complete(_request())
    assert fake.calls == 4  # 第一次＋重試 3 次
    assert log.records[0].status == "failed"
    assert log.records[0].error_code == "AI_PROVIDER_RATE_LIMITED"


async def test_five_consecutive_server_errors_open_the_circuit() -> None:
    fake = FakeProvider(default=FakeStep.error(503))
    state = InMemoryStateStore()
    gateway = make_test_gateway(
        providers=[fake], state=state, settings=gateway_test_settings(ai_max_retries=0)
    )
    for _ in range(5):
        with pytest.raises(ProviderUnavailableError):
            await gateway.complete(_request())
    assert fake.calls == 5

    with pytest.raises(CircuitOpenError) as info:
        await gateway.complete(_request())
    assert info.value.code == "AI_CIRCUIT_OPEN"
    assert 1 <= info.value.retry_after <= 60
    assert fake.calls == 5  # 熔斷期間不呼叫 Provider

    statuses = {s.name: s for s in await gateway.provider_statuses()}
    assert statuses["anthropic"].circuit_open_seconds > 0


async def test_circuit_recovers_after_open_period() -> None:
    now = [0.0]
    state = InMemoryStateStore(now=lambda: now[0])
    fake = FakeProvider([FakeStep.error(500)] * 5)
    gateway = make_test_gateway(
        providers=[fake], state=state, settings=gateway_test_settings(ai_max_retries=0)
    )
    for _ in range(5):
        with pytest.raises(ProviderUnavailableError):
            await gateway.complete(_request())
    with pytest.raises(CircuitOpenError):
        await gateway.complete(_request())
    now[0] += 61
    assert (await gateway.complete(_request())).text == "OK"


async def test_success_resets_consecutive_failures() -> None:
    fake = FakeProvider([FakeStep.error(500)] * 4 + [FakeStep.reply()] + [FakeStep.error(500)] * 4)
    gateway = make_test_gateway(providers=[fake], settings=gateway_test_settings(ai_max_retries=0))
    for step in range(9):
        if step == 4:
            await gateway.complete(_request())
            continue
        with pytest.raises(ProviderUnavailableError):
            await gateway.complete(_request())
    # 4 次失敗 + 成功 + 4 次失敗：沒有連續 5 次，所以還沒熔斷
    assert (await gateway.complete(_request())).text == "OK"


async def test_rate_limits_do_not_count_toward_circuit() -> None:
    fake = FakeProvider([FakeStep.error(429)] * 6)
    gateway = make_test_gateway(providers=[fake], settings=gateway_test_settings(ai_max_retries=0))
    for _ in range(6):
        with pytest.raises(ProviderRateLimitedError):
            await gateway.complete(_request())
    assert (await gateway.complete(_request())).text == "OK"


async def test_slow_provider_times_out_with_clear_error() -> None:
    fake = FakeProvider([FakeStep.delay(1.0)])
    log = InMemoryCallLogStore()
    gateway = make_test_gateway(
        providers=[fake],
        call_log=log,
        settings=gateway_test_settings(ai_request_timeout_seconds=0.05),
    )
    with pytest.raises(ProviderTimeoutError) as info:
        await gateway.complete(_request())
    assert info.value.code == "AI_PROVIDER_TIMEOUT"
    assert "逾時" in info.value.message
    assert fake.calls == 1  # 逾時不重試
    assert log.records[0].error_code == "AI_PROVIDER_TIMEOUT"


async def test_provider_timeout_error_is_mapped() -> None:
    gateway = make_test_gateway(providers=[FakeProvider([FakeStep.timeout()])])
    with pytest.raises(ProviderTimeoutError):
        await gateway.complete(_request())


async def test_unconfigured_and_unimplemented_providers_are_rejected() -> None:
    from jb_one_llm.providers import LocalProvider, OpenAIProvider

    gateway = make_test_gateway(
        providers=[FakeProvider(is_configured=False), OpenAIProvider(), LocalProvider()]
    )
    with pytest.raises(ProviderNotConfiguredError):
        await gateway.complete(_request())
    with pytest.raises(ProviderNotImplementedError):
        await gateway.complete(_request(provider="openai"))
    with pytest.raises(ProviderNotImplementedError):
        await gateway.complete(_request(provider="nope"))
    with pytest.raises(NotImplementedError):
        await OpenAIProvider().complete(_request(model="x"), timeout=1)


async def test_missing_price_records_null_cost_and_warns(caplog: pytest.LogCaptureFixture) -> None:
    log = InMemoryCallLogStore()
    gateway = make_test_gateway(call_log=log)
    with caplog.at_level(logging.WARNING, logger="jb_one_llm.gateway"):
        response = await gateway.complete(_request(model="claude-unknown-model"))
    assert response.cost_twd is None
    assert log.records[0].cost_twd is None
    assert "llm_price_missing" in caplog.text
    usage = await gateway.monthly_usage(fresh=True)
    assert usage.usage.unpriced_calls == 1


async def test_stream_yields_deltas_then_done_and_records() -> None:
    fake = FakeProvider([FakeStep.reply("需求分析完成", input_tokens=20, output_tokens=8)])
    log = InMemoryCallLogStore()
    gateway = make_test_gateway(providers=[fake], call_log=log)
    events = [event async for event in gateway.stream(_request(metadata=RequestMetadata()))]
    deltas = [e.text for e in events if isinstance(e, TextDelta)]
    assert "".join(deltas) == "需求分析完成"
    assert len(deltas) > 1
    done = events[-1]
    assert isinstance(done, StreamDone)
    assert done.response.text == "需求分析完成"
    assert done.response.usage.output_tokens == 8
    assert log.records[0].stream is True
    assert log.records[0].status == "succeeded"


async def test_stream_retries_before_first_delta() -> None:
    fake = FakeProvider([FakeStep.error(529), FakeStep.reply("OK")])
    gateway = make_test_gateway(providers=[fake])
    events = [e async for e in gateway.stream(_request())]
    assert isinstance(events[-1], StreamDone)
    assert fake.calls == 2


async def test_stream_cancelled_by_consumer_is_recorded() -> None:
    log = InMemoryCallLogStore()
    gateway = make_test_gateway(providers=[FakeProvider([FakeStep.reply("abcdef")])], call_log=log)
    agen = gateway.stream(_request())
    await anext(agen)
    await agen.aclose()
    assert log.records[0].error_code == "CANCELLED"


async def test_monthly_usage_is_cached_and_invalidated_after_calls() -> None:
    class CountingLog(InMemoryCallLogStore):
        queries = 0

        async def monthly_usage(self, month_start: datetime):  # type: ignore[no-untyped-def]
            CountingLog.queries += 1
            return await super().monthly_usage(month_start)

    log = CountingLog()
    gateway = make_test_gateway(call_log=log)
    first = await gateway.monthly_usage()
    await gateway.monthly_usage()
    assert CountingLog.queries == 1
    assert first.usage.calls == 0
    await gateway.complete(_request())  # 預算檢查讀快取，寫入後清掉快取
    after = await gateway.monthly_usage()
    assert after.usage.calls == 1
    assert after.percent >= 0


def test_month_start_is_utc() -> None:
    local = datetime(2026, 12, 1, 3, 0, tzinfo=UTC)
    assert month_start_of(local) == datetime(2026, 12, 1, tzinfo=UTC)


def test_settings_never_reveal_api_key() -> None:
    settings = load_gateway_settings(anthropic_api_key=SECRET_KEY)
    assert settings.anthropic_configured
    assert SECRET_KEY not in repr(settings)
    assert SECRET_KEY not in settings.model_dump_json()
    assert not load_gateway_settings(anthropic_api_key="  ").anthropic_configured


def test_invalid_price_json_is_a_configuration_error() -> None:
    from jb_one_llm import GatewayConfigurationError

    with pytest.raises(GatewayConfigurationError) as info:
        load_gateway_settings(anthropic_prices_json='{"m": {"input": "x"}}')
    assert "ANTHROPIC_PRICES_JSON" in str(info.value)


# ---- AnthropicProvider 的轉換（不連網路）----


def test_build_params_maps_request_to_messages_api() -> None:
    request = _request(
        "hi",
        model="claude-opus-5-5",
        system="sys",
        max_tokens=100,
        tools=[ToolDefinition(name="t", description="d", input_schema={"type": "object"})],
    )
    params = build_params(request)
    assert params == {
        "model": "claude-opus-5-5",
        "max_tokens": 100,
        "messages": [{"role": "user", "content": "hi"}],
        "system": "sys",
        "tools": [{"name": "t", "description": "d", "input_schema": {"type": "object"}}],
    }
    assert "temperature" not in params
    assert build_params(_request(model="m", temperature=0.2))["temperature"] == 0.2


def test_build_params_tool_choice_forces_named_tool() -> None:
    tool = ToolDefinition(name="submit", description="d", input_schema={"type": "object"})
    forced = _request(model="m", tools=[tool], tool_choice=ToolChoice(type="tool", name="submit"))
    assert build_params(forced)["tool_choice"] == {"type": "tool", "name": "submit"}
    assert build_params(_request(model="m", tool_choice=ToolChoice(type="any")))["tool_choice"] == {
        "type": "any"
    }
    assert "tool_choice" not in build_params(_request(model="m", tools=[tool]))


def test_mask_text_uses_gateway_rules() -> None:
    result = make_test_gateway().mask_text("聯絡 0912345678")
    assert "0912345678" not in result.text
    assert sum(result.hits.values()) == 1


def test_convert_message_keeps_text_tool_use_and_thinking() -> None:
    message = SimpleNamespace(
        model="claude-sonnet-5-5",
        stop_reason="tool_use",
        usage=SimpleNamespace(input_tokens=11, output_tokens=7),
        content=[
            SimpleNamespace(type="thinking", thinking="", signature="sig"),
            SimpleNamespace(type="text", text="好"),
            SimpleNamespace(type="tool_use", id="tu", name="t", input={"a": 1}),
            SimpleNamespace(type="server_tool_use"),
        ],
    )
    converted = convert_message(message)
    assert [b.type for b in converted.content] == ["thinking", "text", "tool_use"]
    assert converted.usage.input_tokens == 11
    assert converted.stop_reason == "tool_use"


def test_sdk_errors_are_translated() -> None:
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    rate = translate_error(
        anthropic.RateLimitError(
            "rl",
            response=httpx2.Response(429, headers={"retry-after": "3"}, request=req),
            body=None,
        )
    )
    assert (rate.kind, rate.retry_after, rate.retryable) == ("rate_limit", 3.0, True)
    server = translate_error(
        anthropic.InternalServerError("x", response=httpx2.Response(503, request=req), body=None)
    )
    assert (server.kind, server.counts_as_failure) == ("server", True)
    timeout = translate_error(anthropic.APITimeoutError(request=req))
    assert (timeout.kind, timeout.retryable) == ("timeout", False)
    auth = translate_error(
        anthropic.AuthenticationError("bad", response=httpx2.Response(401, request=req), body=None)
    )
    assert auth.kind == "auth"
    bad = translate_error(
        anthropic.BadRequestError("bad", response=httpx2.Response(400, request=req), body=None)
    )
    assert (bad.kind, bad.retryable) == ("bad_request", False)


def test_anthropic_provider_configured_only_with_key() -> None:
    from jb_one_llm.providers import AnthropicProvider

    assert not AnthropicProvider(None).configured
    assert AnthropicProvider(SECRET_KEY).configured
