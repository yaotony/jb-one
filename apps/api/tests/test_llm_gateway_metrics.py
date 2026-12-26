"""AI Gateway 的 Prometheus 指標（#45）：假 Provider 呼叫後，呼叫、失敗、Token、成本、熔斷遞增。"""

from __future__ import annotations

import pytest
from prometheus_client import REGISTRY

from jb_one_llm import (
    CircuitOpenError,
    GatewayRequest,
    Message,
    ProviderNotConfiguredError,
    ProviderUnavailableError,
    RequestMetadata,
    StreamDone,
)
from jb_one_llm.testing import FakeProvider, FakeStep, gateway_test_settings, make_test_gateway

MODEL = gateway_test_settings().anthropic_default_model


def _request(agent_code: str = "A01") -> GatewayRequest:
    return GatewayRequest(
        messages=[Message(role="user", content="你好")],
        metadata=RequestMetadata(agent_code=agent_code),
    )


def value(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


async def test_successful_call_increments_calls_tokens_cost_and_latency() -> None:
    calls = value(
        "jb_one_ai_calls_total",
        provider="anthropic",
        model=MODEL,
        agent_code="A01",
        status="succeeded",
    )
    tokens_in = value(
        "jb_one_ai_tokens_total", provider="anthropic", model=MODEL, direction="input"
    )
    tokens_out = value(
        "jb_one_ai_tokens_total", provider="anthropic", model=MODEL, direction="output"
    )
    cost = value("jb_one_ai_cost_twd_total", provider="anthropic", model=MODEL)
    latency = value(
        "jb_one_ai_call_duration_seconds_count", provider="anthropic", status="succeeded"
    )

    fake = FakeProvider([FakeStep.reply("收到", input_tokens=1000, output_tokens=500)])
    response = await make_test_gateway(providers=[fake]).complete(_request())

    assert (
        value(
            "jb_one_ai_calls_total",
            provider="anthropic",
            model=MODEL,
            agent_code="A01",
            status="succeeded",
        )
        == calls + 1
    )
    assert (
        value("jb_one_ai_tokens_total", provider="anthropic", model=MODEL, direction="input")
        == tokens_in + 1000
    )
    assert (
        value("jb_one_ai_tokens_total", provider="anthropic", model=MODEL, direction="output")
        == tokens_out + 500
    )
    assert response.cost_twd is not None and response.cost_twd > 0
    assert value("jb_one_ai_cost_twd_total", provider="anthropic", model=MODEL) == pytest.approx(
        cost + float(response.cost_twd)
    )
    assert (
        value("jb_one_ai_call_duration_seconds_count", provider="anthropic", status="succeeded")
        == latency + 1
    )


async def test_stream_call_is_counted_once() -> None:
    labels = {"provider": "anthropic", "model": MODEL, "agent_code": "A07", "status": "succeeded"}
    before = value("jb_one_ai_calls_total", **labels)
    gateway = make_test_gateway(providers=[FakeProvider([FakeStep.reply("串流")])])
    events = [event async for event in gateway.stream(_request("A07"))]
    assert isinstance(events[-1], StreamDone)
    assert value("jb_one_ai_calls_total", **labels) == before + 1


async def test_failures_and_circuit_breaker_are_counted() -> None:
    failed = {"provider": "anthropic", "model": MODEL, "agent_code": "A02", "status": "failed"}
    calls_failed = value("jb_one_ai_calls_total", **failed)
    unavailable = value(
        "jb_one_ai_call_failures_total", provider="anthropic", error_code="AI_PROVIDER_UNAVAILABLE"
    )
    circuit_failures = value(
        "jb_one_ai_call_failures_total", provider="anthropic", error_code="AI_CIRCUIT_OPEN"
    )
    opened = value("jb_one_ai_circuit_opened_total", provider="anthropic")
    rejected = value("jb_one_ai_circuit_rejections_total", provider="anthropic")

    gateway = make_test_gateway(
        providers=[FakeProvider([FakeStep.error(500)] * 2)],
        settings=gateway_test_settings(ai_max_retries=0, ai_circuit_failure_threshold=2),
    )
    for _ in range(2):
        with pytest.raises(ProviderUnavailableError):
            await gateway.complete(_request("A02"))
    with pytest.raises(CircuitOpenError):
        await gateway.complete(_request("A02"))

    assert value("jb_one_ai_calls_total", **failed) == calls_failed + 2
    assert (
        value(
            "jb_one_ai_call_failures_total",
            provider="anthropic",
            error_code="AI_PROVIDER_UNAVAILABLE",
        )
        == unavailable + 2
    )
    assert value("jb_one_ai_circuit_opened_total", provider="anthropic") == opened + 1
    assert value("jb_one_ai_circuit_rejections_total", provider="anthropic") == rejected + 1
    # 熔斷中被擋下的呼叫沒有送到 Provider，算失敗但不算一次呼叫
    assert (
        value("jb_one_ai_call_failures_total", provider="anthropic", error_code="AI_CIRCUIT_OPEN")
        == circuit_failures + 1
    )
    assert value("jb_one_ai_calls_total", **failed) == calls_failed + 2


async def test_rejection_before_provider_is_counted_as_failure() -> None:
    labels = {"provider": "anthropic", "error_code": "AI_PROVIDER_NOT_CONFIGURED"}
    before = value("jb_one_ai_call_failures_total", **labels)

    class Unconfigured(FakeProvider):
        @property
        def configured(self) -> bool:
            return False

    with pytest.raises(ProviderNotConfiguredError):
        await make_test_gateway(providers=[Unconfigured()]).complete(_request())
    assert value("jb_one_ai_call_failures_total", **labels) == before + 1
