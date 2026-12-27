"""`/api/v1/ai/*` 與 `/api/v1/agents`：權限、假 Provider 測試連線、API key 不外洩。

連真的 PostgreSQL／Redis；模型一律用 `jb_one_llm.testing.FakeProvider`，不連 Anthropic。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.permissions import AUDITOR, GENERAL_USER, IT_ADMIN, SYSTEM_ADMIN
from app.models import AuditLog, LlmCall
from app.services.llm_calls import SqlCallLogStore
from jb_one_llm import AIGateway, RedisStateStore
from jb_one_llm.providers import AnthropicProvider, LocalProvider, OpenAIProvider
from jb_one_llm.testing import FakeProvider, FakeStep, gateway_test_settings
from tests.conftest import ClientFactory, create_user
from tests.project_helpers import Actor, sign_in

pytestmark = pytest.mark.integration

USAGE = "/api/v1/ai/usage"
PROVIDERS = "/api/v1/ai/providers"
TEST_ANTHROPIC = "/api/v1/ai/providers/anthropic/test"
AGENTS = "/api/v1/agents"
SECRET_KEY = "sk-ant-api03-JB-ONE-TEST-SECRET-DO-NOT-LEAK-0123456789"


def _install_gateway(
    fake: FakeProvider | None, *, api_key: str | None = SECRET_KEY, **settings: object
) -> Callable[[FastAPI], None]:
    """把 app 的 Gateway 換成測試設定（獨立 Redis 前綴、重試不等待）；有給 fake 就注入。"""

    def configure(app: FastAPI) -> None:
        gateway_settings = gateway_test_settings(
            anthropic_api_key=api_key,
            ai_redis_key_prefix=f"jb-one-test:ai:{uuid.uuid4().hex}",
            **settings,
        )
        key = gateway_settings.anthropic_api_key
        gateway = AIGateway(
            gateway_settings,
            state=RedisStateStore(app.state.redis.client),
            call_log=SqlCallLogStore(app.state.session_factory),
            providers=[
                AnthropicProvider(None if key is None else key.get_secret_value()),
                OpenAIProvider(),
                LocalProvider(),
            ],
        )
        if fake is not None:
            gateway.set_provider(fake)
        app.state.ai_gateway = gateway

    return configure


@asynccontextmanager
async def _actors(
    make_auth_client: ClientFactory,
    database_url: str,
    configure: Callable[[FastAPI], None],
    *roles: str,
) -> AsyncIterator[list[Actor]]:
    async with make_auth_client(configure=configure) as client:
        actors = [await sign_in(client, await create_user(database_url, roles=(r,))) for r in roles]
        yield actors


async def _rows(database_url: str, stmt: Any) -> list[Any]:
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as conn:
            return list((await conn.execute(stmt)).all())
    finally:
        await engine.dispose()


async def test_endpoints_require_login(make_auth_client: ClientFactory) -> None:
    async with make_auth_client(configure=_install_gateway(FakeProvider())) as client:
        for path in (USAGE, PROVIDERS, AGENTS):
            assert (await client.get(path)).status_code == 401
        assert (await client.post(TEST_ANTHROPIC)).status_code == 401


async def test_usage_permissions_and_shape(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    configure = _install_gateway(FakeProvider(), ai_monthly_budget_twd=5000)
    async with _actors(
        make_auth_client, migrated_database, configure, IT_ADMIN, AUDITOR, GENERAL_USER
    ) as (it_admin, auditor, general):
        assert (await general.get(USAGE)).status_code == 403
        assert (await auditor.get(USAGE)).status_code == 200
        response = await it_admin.get(USAGE)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert set(data) == {
        "month",
        "calls",
        "input_tokens",
        "output_tokens",
        "cost_twd",
        "budget_twd",
        "budget_percent",
        "unpriced_calls",
    }
    assert data["budget_twd"] == 5000
    assert len(data["month"]) == 7
    expected = round(data["cost_twd"] / 5000 * 100, 1)
    assert abs(data["budget_percent"] - expected) <= 0.1


async def test_usage_reflects_new_calls(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    fake = FakeProvider(default=FakeStep.reply("OK", input_tokens=1000, output_tokens=500))
    async with _actors(make_auth_client, migrated_database, _install_gateway(fake), IT_ADMIN) as (
        it_admin,
    ):
        before = (await it_admin.get(USAGE)).json()["data"]
        assert (await it_admin.post(TEST_ANTHROPIC, {})).status_code == 200
        after = (await it_admin.get(USAGE)).json()["data"]
    assert after["calls"] == before["calls"] + 1
    assert after["input_tokens"] == before["input_tokens"] + 1000
    assert after["output_tokens"] == before["output_tokens"] + 500
    assert after["cost_twd"] == pytest.approx(before["cost_twd"] + 0.224, abs=0.0001)


async def test_usage_by_stage_groups_calls_by_metadata_stage(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    """#55：成本分項依 llm_calls.metadata.stage 彙總；沒有 stage 的呼叫不列入，需 ai.usage.read。"""
    stages_path = f"{USAGE}/stages"
    # 測試資料庫是共用的：階段名稱加隨機尾碼，重跑時不會累加到上一次的資料
    suffix = uuid.uuid4().hex[:8]
    backend, frontend = f"zz_backend_{suffix}", f"zz_frontend_{suffix}"

    engine = create_async_engine(migrated_database)
    try:
        async with AsyncSession(engine) as session:
            session.add_all(
                LlmCall(
                    provider="anthropic",
                    model="m",
                    status="succeeded",
                    input_tokens=100,
                    output_tokens=50,
                    cost_twd=cost,
                    masked_prompt_hash="0" * 64,
                    call_metadata=meta,
                )
                for cost, meta in [
                    (Decimal("3.5"), {"stage": backend}),
                    (Decimal("1.25"), {"stage": backend}),
                    (Decimal("0.5"), {"stage": frontend}),
                    (Decimal("9"), {}),
                ]
            )
            await session.commit()
    finally:
        await engine.dispose()
    async with _actors(
        make_auth_client,
        migrated_database,
        _install_gateway(FakeProvider()),
        IT_ADMIN,
        GENERAL_USER,
    ) as (it_admin, general):
        assert (await general.get(stages_path)).status_code == 403
        response = await it_admin.get(stages_path)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert len(data["month"]) == 7
    by_stage = {item["stage"]: item for item in data["stages"]}
    assert by_stage[backend]["calls"] == 2
    assert by_stage[backend]["cost_twd"] == pytest.approx(4.75)
    assert by_stage[backend]["input_tokens"] == 200
    assert by_stage[frontend]["cost_twd"] == pytest.approx(0.5)
    assert "" not in by_stage
    costs = [item["cost_twd"] for item in data["stages"]]
    assert costs == sorted(costs, reverse=True)


async def test_providers_status_without_key(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    async with _actors(
        make_auth_client, migrated_database, _install_gateway(None, api_key=None), IT_ADMIN
    ) as (it_admin,):
        response = await it_admin.get(PROVIDERS)
        test = await it_admin.post(TEST_ANTHROPIC, {})
    providers = {item["name"]: item for item in response.json()["data"]}
    assert providers["anthropic"]["configured"] is False
    assert providers["anthropic"]["implemented"] is True
    assert providers["anthropic"]["default_model"] == "claude-sonnet-5-5"
    assert providers["openai"]["implemented"] is False
    assert providers["local"]["configured"] is False
    assert test.status_code == 503
    assert test.json()["error"]["code"] == "AI_PROVIDER_NOT_CONFIGURED"


async def test_provider_test_requires_agents_manage(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    fake = FakeProvider()
    async with _actors(
        make_auth_client, migrated_database, _install_gateway(fake), AUDITOR, GENERAL_USER
    ) as (auditor, general):
        assert (await auditor.get(PROVIDERS)).status_code == 200
        assert (await general.get(PROVIDERS)).status_code == 403
        for actor in (auditor, general):
            response = await actor.post(TEST_ANTHROPIC, {})
            assert response.status_code == 403
            assert response.json()["error"]["code"] == "FORBIDDEN"
    assert fake.calls == 0


async def test_provider_test_succeeds_with_fake_provider(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    fake = FakeProvider([FakeStep.reply("OK", input_tokens=12, output_tokens=3)])
    async with _actors(make_auth_client, migrated_database, _install_gateway(fake), IT_ADMIN) as (
        it_admin,
    ):
        response = await it_admin.post(TEST_ANTHROPIC, {})
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["reply"] == "OK"
    assert data["model"] == "claude-sonnet-5-5"
    assert (data["input_tokens"], data["output_tokens"]) == (12, 3)
    assert data["latency_ms"] >= 0
    assert data["cost_twd"] == pytest.approx((12 * 2 + 3 * 10) / 1_000_000 * 32, abs=0.0001)
    assert fake.requests[0].messages[0].content == "請回覆 OK"

    call_id = uuid.UUID(data["call_id"])
    (call,) = await _rows(migrated_database, select(LlmCall).where(LlmCall.id == call_id))
    assert call.agent_code == "system.test"
    assert call.user_id == it_admin.id
    assert call.status == "succeeded"
    assert call.provider == "anthropic"
    assert (call.input_tokens, call.output_tokens) == (12, 3)
    assert call.masked_hits == {}
    assert len(call.masked_prompt_hash) == 64

    audits = await _rows(
        migrated_database,
        select(AuditLog.action, AuditLog.details).where(
            AuditLog.user_id == it_admin.id, AuditLog.action == "ai.provider.test"
        ),
    )
    assert [(a, d["outcome"]) for a, d in audits] == [("ai.provider.test", "succeeded")]


async def test_provider_test_gateway_errors_use_unified_format(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    fake = FakeProvider(default=FakeStep.error(503))
    configure = _install_gateway(fake, ai_max_retries=0)
    async with _actors(make_auth_client, migrated_database, configure, SYSTEM_ADMIN) as (admin,):
        for _ in range(5):
            response = await admin.post(TEST_ANTHROPIC, {})
            assert response.status_code == 502
            assert response.json()["error"]["code"] == "AI_PROVIDER_UNAVAILABLE"
        opened = await admin.post(TEST_ANTHROPIC, {})
        providers = {p["name"]: p for p in (await admin.get(PROVIDERS)).json()["data"]}
        assert (await admin.post("/api/v1/ai/providers/openai/test", {})).status_code == 501
        assert (await admin.post("/api/v1/ai/providers/nope/test", {})).status_code == 404
    assert opened.status_code == 503
    assert opened.json() == {
        "success": False,
        "error": {
            "code": "AI_CIRCUIT_OPEN",
            "message": opened.json()["error"]["message"],
            "details": [],
        },
    }
    assert int(opened.headers["Retry-After"]) >= 1
    assert providers["anthropic"]["circuit_open"] is True
    assert fake.calls == 5


async def test_monthly_budget_exceeded_returns_402(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    fake = FakeProvider(default=FakeStep.reply("OK", input_tokens=10_000, output_tokens=10_000))
    configure = _install_gateway(fake, ai_monthly_budget_twd="0.0001")
    async with _actors(make_auth_client, migrated_database, configure, IT_ADMIN) as (it_admin,):
        first = await it_admin.post(TEST_ANTHROPIC, {})
        second = await it_admin.post(TEST_ANTHROPIC, {})
        usage = (await it_admin.get(USAGE)).json()["data"]
    # 共用的測試資料庫本月可能已有其他測試的成本，第一次也可能就被擋；至少要有一次 402。
    assert first.status_code in (200, 402)
    assert second.status_code == 402
    assert second.json()["error"]["code"] == "AI_BUDGET_EXCEEDED"
    assert usage["budget_percent"] >= 100


async def test_agents_list(make_auth_client: ClientFactory, migrated_database: str) -> None:
    configure = _install_gateway(FakeProvider())
    async with _actors(make_auth_client, migrated_database, configure, AUDITOR, GENERAL_USER) as (
        auditor,
        general,
    ):
        assert (await general.get(AGENTS)).status_code == 403
        response = await auditor.get(AGENTS)
    assert response.status_code == 200
    items = response.json()["data"]
    assert [item["code"] for item in items] == [f"A{n:02d}" for n in range(1, 13)]
    implemented = [item["code"] for item in items if item["implemented"]]
    # A03 服務合約（#52）、A05～A07 程式碼階段（#53）、A12 Maintenance Agent（#57）、
    # A04 UI 生成與 A08 流程（#86）、A10 Security Agent（#74）、A11 DevOps Agent（#77）與
    # A09 QA Agent（#75，平台邏輯）
    assert implemented == [
        "A01",
        "A02",
        "A03",
        "A04",
        "A05",
        "A06",
        "A07",
        "A08",
        "A09",
        "A10",
        "A11",
        "A12",
    ]
    assert all(item["status"] == "disabled" for item in items if not item["implemented"])
    assert all(item["model_provider"] == "anthropic" for item in items)
    assert "system_prompt" not in items[0]


async def test_api_key_never_appears_in_responses_logs_or_audit(
    make_auth_client: ClientFactory,
    migrated_database: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeProvider([FakeStep.reply("OK"), FakeStep.error(400)])
    bodies: list[str] = []
    async with _actors(make_auth_client, migrated_database, _install_gateway(fake), IT_ADMIN) as (
        it_admin,
    ):
        for response in (
            await it_admin.get(PROVIDERS),
            await it_admin.get(USAGE),
            await it_admin.post(TEST_ANTHROPIC, {}),
            await it_admin.post(TEST_ANTHROPIC, {}),
            await it_admin.get(AGENTS),
        ):
            bodies.append(response.text + str(dict(response.headers)))
        user_id = it_admin.id

    output = capsys.readouterr()
    assert SECRET_KEY not in "".join(bodies)
    assert SECRET_KEY not in output.out + output.err
    audits = await _rows(
        migrated_database, select(AuditLog.details).where(AuditLog.user_id == user_id)
    )
    assert audits
    assert SECRET_KEY not in repr(audits)
    calls = await _rows(migrated_database, select(LlmCall).where(LlmCall.user_id == user_id))
    assert len(calls) == 2
    assert SECRET_KEY not in repr([c._mapping for c in calls])


async def test_real_app_gateway_reads_key_only_from_gateway_settings(
    make_client: ClientFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """create_app 從環境變數組出 Gateway；key 存在時 provider 狀態為已設定，回應不含 key。"""
    monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET_KEY)
    async with make_client() as client:
        transport = client._transport
        assert isinstance(transport, httpx.ASGITransport)
        app = transport.app
        assert isinstance(app, FastAPI)
        gateway: AIGateway = app.state.ai_gateway
        anthropic = gateway.provider("anthropic")
        assert anthropic is not None and anthropic.configured
        assert SECRET_KEY not in repr(app.state.settings)
