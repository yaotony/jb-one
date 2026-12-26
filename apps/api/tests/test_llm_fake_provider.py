"""壓力測試用假 Provider（#50）：只在非 production 由 `AI_FAKE_PROVIDER` 啟用，行為固定。"""

from __future__ import annotations

import pytest

from jb_one_llm import (
    GatewayConfigurationError,
    GatewayRequest,
    Message,
    StreamDone,
    ToolChoice,
    ToolDefinition,
    build_gateway,
    load_gateway_settings,
)
from jb_one_llm.providers.loadtest import INPUT_TOKENS, OUTPUT_TOKENS, LoadTestProvider
from jb_one_llm.testing import InMemoryCallLogStore, InMemoryStateStore

_TOOL = ToolDefinition(name="submit_x", description="交付", input_schema={"type": "object"})


def _request(**kwargs: object) -> GatewayRequest:
    return GatewayRequest(messages=[Message(role="user", content="你好")], **kwargs)


def _gateway(monkeypatch: pytest.MonkeyPatch, **env: str):  # type: ignore[no-untyped-def]
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    settings = load_gateway_settings()
    return settings, build_gateway(
        settings,
        state=InMemoryStateStore(),
        call_log=InMemoryCallLogStore(),
        fake_tool_inputs={"submit_x": {"ok": True}},
    )


def test_fake_provider_is_off_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AI_FAKE_PROVIDER", raising=False)
    settings = load_gateway_settings()
    assert settings.ai_fake_provider is False
    assert settings.ai_fake_provider_delay_seconds == 1.0


def test_fake_provider_rejected_in_production(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AI_FAKE_PROVIDER", "true")
    monkeypatch.setenv("APP_ENV", "production")
    with pytest.raises(GatewayConfigurationError, match="AI_FAKE_PROVIDER"):
        load_gateway_settings()


@pytest.mark.parametrize("env", ["development", "test", "staging"])
def test_fake_provider_allowed_outside_production(
    monkeypatch: pytest.MonkeyPatch, env: str
) -> None:
    monkeypatch.setenv("AI_FAKE_PROVIDER", "true")
    monkeypatch.setenv("APP_ENV", env)
    assert load_gateway_settings().ai_fake_provider is True


async def test_gateway_uses_fake_provider_without_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, gateway = _gateway(
        monkeypatch,
        AI_FAKE_PROVIDER="true",
        APP_ENV="development",
        AI_FAKE_PROVIDER_DELAY_SECONDS="0",
    )

    response = await gateway.complete(_request())

    assert response.text == "壓力測試假回應"
    assert response.usage.input_tokens == INPUT_TOKENS
    assert response.usage.output_tokens == OUTPUT_TOKENS
    statuses = {s.name: s.configured for s in await gateway.provider_statuses()}
    assert statuses["anthropic"] is True


async def test_fake_provider_calls_forced_tool_with_given_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, gateway = _gateway(monkeypatch, AI_FAKE_PROVIDER="true", AI_FAKE_PROVIDER_DELAY_SECONDS="0")

    events = [
        event
        async for event in gateway.stream(
            _request(tools=[_TOOL], tool_choice=ToolChoice(type="tool", name="submit_x"))
        )
    ]

    done = events[-1]
    assert isinstance(done, StreamDone)
    assert [(c.name, c.input) for c in done.response.tool_calls] == [("submit_x", {"ok": True})]


async def test_fake_provider_falls_back_to_text_without_known_tool() -> None:
    provider = LoadTestProvider(delay_seconds=0, tool_inputs={"other": {"a": 1}})

    response = await provider.complete(_request(tools=[_TOOL]), timeout=5)

    assert [type(block).__name__ for block in response.content] == ["TextBlock"]
    assert response.stop_reason == "end_turn"


def test_real_provider_when_fake_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AI_FAKE_PROVIDER", raising=False)
    _, gateway = _gateway(monkeypatch)
    assert not isinstance(gateway.provider("anthropic"), LoadTestProvider)
