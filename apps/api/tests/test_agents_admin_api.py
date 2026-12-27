"""`/api/v1/agents` 管理端點：權限矩陣、未實作 409、模型 422、7 日成本、稽核前後值。

連真的 PostgreSQL／Redis。每個測試結束後把 A01、A02、A03 的設定還原成種子值。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.permissions import (
    AUDITOR,
    DEPARTMENT_ADMIN,
    DEVELOPER,
    GENERAL_USER,
    IT_ADMIN,
    SYSTEM_ADMIN,
)
from app.models import Agent, AuditLog, LlmCall
from jb_one_llm.agents_catalog import AGENTS_BY_CODE
from tests.conftest import ClientFactory, create_user
from tests.project_helpers import Actor, sign_in

pytestmark = pytest.mark.integration

AGENTS = "/api/v1/agents"


async def _run(database_url: str, *statements: Any) -> list[Any]:
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            results: list[Any] = []
            for stmt in statements:
                result = await conn.execute(stmt)
                results.append(list(result.all()) if result.returns_rows else [])
            return results
    finally:
        await engine.dispose()


async def _agent_ids(database_url: str) -> dict[str, str]:
    (rows,) = await _run(database_url, select(Agent.code, Agent.id))
    return {code: str(agent_id) for code, agent_id in rows}


@pytest.fixture
async def agent_ids(migrated_database: str) -> AsyncIterator[dict[str, str]]:
    ids = await _agent_ids(migrated_database)
    yield ids
    resets = []
    for code in ("A01", "A02", "A03", "A04", "A05", "A06", "A07", "A08"):
        definition = AGENTS_BY_CODE[code]
        resets.append(
            update(Agent)
            .where(Agent.code == code)
            .values(
                model_name=definition.model_name,
                token_budget=definition.token_budget,
                timeout_seconds=definition.timeout_seconds,
                max_retries=definition.max_retries,
                status="enabled",
            )
        )
    await _run(migrated_database, *resets)


async def _actor(client: Any, database_url: str, role: str) -> Actor:
    return await sign_in(client, await create_user(database_url, roles=(role,)))


async def test_list_has_cost_7d_aggregated_from_llm_calls(
    make_auth_client: ClientFactory, migrated_database: str, agent_ids: dict[str, str]
) -> None:
    now = datetime.now(UTC)

    def call(agent_code: str | None, cost: str | None, age_days: int) -> LlmCall:
        return LlmCall(
            created_at=now - timedelta(days=age_days),
            provider="anthropic",
            model="claude-sonnet-5-5",
            status="succeeded",
            masked_prompt_hash="h" * 64,
            agent_code=agent_code,
            cost_twd=None if cost is None else Decimal(cost),
        )

    engine = create_async_engine(migrated_database)
    async with async_sessionmaker(engine)() as session:
        session.add_all(
            [
                call("A02", "1.2500", 1),
                call("A02", "0.7500", 6),
                call("A02", "9.0000", 8),  # 超過 7 日，不計
                call("A02", None, 2),  # 缺價格：成本不計，次數計入
                call("A01", "0.5000", 0),
                call(None, "3.0000", 0),  # 沒有 agent_code，不算在任何 Agent
            ]
        )
        await session.commit()
    await engine.dispose()

    async with make_auth_client() as client:
        auditor = await _actor(client, migrated_database, AUDITOR)
        response = await auditor.get(AGENTS)
    items = {item["code"]: item for item in response.json()["data"]}
    assert response.status_code == 200
    assert items["A02"]["cost_7d_twd"] >= 2.0
    assert items["A02"]["calls_7d"] >= 3
    # 未實作的 Agent 沒有呼叫（A03 已實作，#52；其他測試可能留下它的呼叫紀錄）
    assert items["A09"]["cost_7d_twd"] == 0
    assert items["A09"]["calls_7d"] == 0
    assert items["A01"]["description"] == AGENTS_BY_CODE["A01"].description
    assert "claude-sonnet-5-5" in response.json()["meta"]["allowed_models"]


async def test_permission_matrix_for_writes(
    make_auth_client: ClientFactory, migrated_database: str, agent_ids: dict[str, str]
) -> None:
    a01 = agent_ids["A01"]
    allowed = (SYSTEM_ADMIN, IT_ADMIN)
    read_only = (AUDITOR,)
    denied = (DEPARTMENT_ADMIN, DEVELOPER, GENERAL_USER)
    async with make_auth_client() as client:
        for role in allowed:
            actor = await _actor(client, migrated_database, role)
            assert (await actor.get(AGENTS)).status_code == 200
            patched = await actor.patch(f"{AGENTS}/{a01}", {"max_retries": 3})
            assert patched.status_code == 200, (role, patched.text)
            assert patched.json()["data"]["max_retries"] == 3
            assert (await actor.post(f"{AGENTS}/{a01}/disable", {})).status_code == 200
            enabled = await actor.post(f"{AGENTS}/{a01}/enable", {})
            assert enabled.status_code == 200
            assert enabled.json()["data"]["status"] == "enabled"
        for role in read_only:
            actor = await _actor(client, migrated_database, role)
            assert (await actor.get(AGENTS)).status_code == 200
            assert (await actor.patch(f"{AGENTS}/{a01}", {"max_retries": 1})).status_code == 403
            assert (await actor.post(f"{AGENTS}/{a01}/disable", {})).status_code == 403
            assert (await actor.post(f"{AGENTS}/{a01}/enable", {})).status_code == 403
        for role in denied:
            actor = await _actor(client, migrated_database, role)
            assert (await actor.get(AGENTS)).status_code == 403
            assert (await actor.patch(f"{AGENTS}/{a01}", {"max_retries": 1})).status_code == 403
            assert (await actor.post(f"{AGENTS}/{a01}/disable", {})).status_code == 403
    (rows,) = await _run(migrated_database, select(Agent.max_retries).where(Agent.code == "A01"))
    assert rows[0][0] == 3  # 被拒絕的請求沒有改到資料


async def test_endpoints_require_login_and_no_create(make_auth_client: ClientFactory) -> None:
    some = str(uuid.uuid4())
    async with make_auth_client() as client:
        assert (await client.patch(f"{AGENTS}/{some}", json={})).status_code == 401
        assert (await client.post(f"{AGENTS}/{some}/enable")).status_code == 401
        assert (await client.post(AGENTS, json={"name": "x"})).status_code == 405


async def test_unimplemented_agent_cannot_be_enabled_or_configured(
    make_auth_client: ClientFactory, migrated_database: str, agent_ids: dict[str, str]
) -> None:
    """P5-b1（#75）起 12 個 Agent 都已實作；未實作的規則仍在（資料庫的 implemented=false 時
    啟用與調整回 409），用暫時把 A09 改回未實作的資料驗證，測完還原。"""
    a09 = agent_ids["A09"]
    await _run(
        migrated_database,
        update(Agent).where(Agent.code == "A09").values(implemented=False, status="disabled"),
    )
    try:
        async with make_auth_client() as client:
            admin = await _actor(client, migrated_database, IT_ADMIN)
            enable = await admin.post(f"{AGENTS}/{a09}/enable", {})
            patch = await admin.patch(f"{AGENTS}/{a09}", {"token_budget": 1000})
            disable = await admin.post(f"{AGENTS}/{a09}/disable", {})
            missing = await admin.post(f"{AGENTS}/{uuid.uuid4()}/enable", {})
        assert enable.status_code == 409
        assert enable.json()["error"]["code"] == "CONFLICT"
        assert patch.status_code == 409
        assert disable.status_code == 200  # 本來就停用，維持停用
        assert disable.json()["data"]["status"] == "disabled"
        assert missing.status_code == 404
        (rows,) = await _run(migrated_database, select(Agent.status).where(Agent.code == "A09"))
        assert rows[0][0] == "disabled"
    finally:
        await _run(
            migrated_database,
            update(Agent).where(Agent.code == "A09").values(implemented=True, status="enabled"),
        )


async def test_architect_agent_is_implemented_and_can_be_toggled(
    make_auth_client: ClientFactory, migrated_database: str, agent_ids: dict[str, str]
) -> None:
    """#52：A03 Architect Agent 已實作，可以停用、啟用、調整設定。"""
    a03 = f"{AGENTS}/{agent_ids['A03']}"
    async with make_auth_client() as client:
        admin = await _actor(client, migrated_database, IT_ADMIN)
        listed = {item["code"]: item for item in (await admin.get(AGENTS)).json()["data"]}
        disable = await admin.post(f"{a03}/disable", {})
        enable = await admin.post(f"{a03}/enable", {})
        patch = await admin.patch(a03, {"token_budget": 150_000, "max_retries": 3})
    assert listed["A03"]["implemented"] is True
    assert listed["A03"]["status"] == "enabled"
    assert disable.status_code == 200 and disable.json()["data"]["status"] == "disabled"
    assert enable.status_code == 200 and enable.json()["data"]["status"] == "enabled"
    assert patch.status_code == 200, patch.text
    assert patch.json()["data"]["token_budget"] == 150_000


async def test_metadata_and_code_agents_can_be_toggled_and_configured(
    make_auth_client: ClientFactory, migrated_database: str, agent_ids: dict[str, str]
) -> None:
    """#86：A04、A08 已實作，與 A06、A07 一樣可啟停、調整（A04 預設 300_000／900／2）。"""
    async with make_auth_client() as client:
        admin = await _actor(client, migrated_database, IT_ADMIN)
        listed = {item["code"]: item for item in (await admin.get(AGENTS)).json()["data"]}
        for code in ("A04", "A06", "A07", "A08"):
            agent = f"{AGENTS}/{agent_ids[code]}"
            assert listed[code]["implemented"] is True, code
            assert listed[code]["status"] == "enabled", code
            disable = await admin.post(f"{agent}/disable", {})
            enable = await admin.post(f"{agent}/enable", {})
            patch = await admin.patch(agent, {"token_budget": 123_000, "max_retries": 1})
            assert disable.status_code == 200, code
            assert disable.json()["data"]["status"] == "disabled", code
            assert enable.status_code == 200, code
            assert enable.json()["data"]["status"] == "enabled", code
            assert patch.status_code == 200, (code, patch.text)
    assert (
        listed["A04"]["token_budget"],
        listed["A04"]["timeout_seconds"],
        listed["A04"]["max_retries"],
    ) == (300_000, 900, 2)


async def test_validation_rejects_bad_model_and_values(
    make_auth_client: ClientFactory, migrated_database: str, agent_ids: dict[str, str]
) -> None:
    a02 = f"{AGENTS}/{agent_ids['A02']}"
    async with make_auth_client() as client:
        admin = await _actor(client, migrated_database, IT_ADMIN)
        bad_model = await admin.patch(a02, {"model_name": "gpt-5"})
        for body in (
            {"token_budget": 0},
            {"timeout_seconds": -1},
            {"max_retries": 11},
            {"max_retries": -1},
            {"model_provider": "openai"},
            {"status": "enabled"},
            {"name": "改名"},
            {},
        ):
            response = await admin.patch(a02, body)
            assert response.status_code == 422, body
    assert bad_model.status_code == 422
    assert bad_model.json()["error"]["code"] == "VALIDATION_ERROR"
    (rows,) = await _run(migrated_database, select(Agent.model_name).where(Agent.code == "A02"))
    assert rows[0][0] == AGENTS_BY_CODE["A02"].model_name


async def test_changes_are_audited_with_before_and_after(
    make_auth_client: ClientFactory, migrated_database: str, agent_ids: dict[str, str]
) -> None:
    a02_id = agent_ids["A02"]
    old = AGENTS_BY_CODE["A02"]
    async with make_auth_client() as client:
        admin = await _actor(client, migrated_database, IT_ADMIN)
        patched = await admin.patch(
            f"{AGENTS}/{a02_id}",
            {
                "model_name": "claude-opus-5-5",
                "token_budget": 123_456,
                "timeout_seconds": old.timeout_seconds,  # 沒變的欄位不進 changes
            },
        )
        await admin.patch(f"{AGENTS}/{a02_id}", {"timeout_seconds": old.timeout_seconds})  # no-op
        await admin.post(f"{AGENTS}/{a02_id}/disable", {})
        await admin.post(f"{AGENTS}/{a02_id}/enable", {})
        user_id = admin.id
    assert patched.status_code == 200
    body = patched.json()["data"]
    assert (body["model_name"], body["token_budget"]) == ("claude-opus-5-5", 123_456)

    (rows,) = await _run(
        migrated_database,
        select(AuditLog.action, AuditLog.resource_type, AuditLog.resource_id, AuditLog.details)
        .where(AuditLog.user_id == user_id, AuditLog.resource_type == "agent")
        .order_by(AuditLog.created_at),
    )
    assert [r[0] for r in rows] == ["agent.updated", "agent.disabled", "agent.enabled"]
    assert all(r[1] == "agent" and r[2] == a02_id for r in rows)
    assert rows[0][3]["code"] == "A02"
    assert rows[0][3]["changes"] == [
        {"field": "model_name", "from": old.model_name, "to": "claude-opus-5-5"},
        {"field": "token_budget", "from": old.token_budget, "to": 123_456},
    ]
    assert rows[1][3]["changes"] == [{"field": "status", "from": "enabled", "to": "disabled"}]
    assert rows[2][3]["changes"] == [{"field": "status", "from": "disabled", "to": "enabled"}]


async def test_platform_logic_agent_hides_model_settings_and_rejects_them(
    make_auth_client: ClientFactory, migrated_database: str, agent_ids: dict[str, str]
) -> None:
    """P5-c #74：A10 Security Agent 是平台邏輯、不呼叫模型；模型與預算等欄位回 409。
    P5-e2 #77：A11 DevOps Agent 也是平台邏輯（建置、合併、測試環境部署）。
    P5-b1 #75：A09 QA Agent 也是平台邏輯（依 DSL 產生測試並在 QA 環境執行）。"""
    a10 = f"{AGENTS}/{agent_ids['A10']}"
    a11 = f"{AGENTS}/{agent_ids['A11']}"
    async with make_auth_client() as client:
        admin = await _actor(client, migrated_database, IT_ADMIN)
        listed = {item["code"]: item for item in (await admin.get(AGENTS)).json()["data"]}
        a11_patch = await admin.patch(a11, {"timeout_seconds": 60})
        rejected = [
            await admin.patch(a10, body)
            for body in (
                {"model_name": "claude-sonnet-5-5"},
                {"token_budget": 1000},
                {"timeout_seconds": 60},
                {"max_retries": 1},
            )
        ]
        disable = await admin.post(f"{a10}/disable", {})
        enable = await admin.post(f"{a10}/enable", {})
    assert listed["A10"]["implemented"] is True and listed["A10"]["platform_logic"] is True
    assert listed["A11"]["implemented"] is True and listed["A11"]["platform_logic"] is True
    assert listed["A09"]["implemented"] is True and listed["A09"]["platform_logic"] is True
    assert listed["A09"]["status"] == "enabled"
    assert listed["A11"]["status"] == "enabled"
    assert a11_patch.status_code == 409
    assert a11_patch.json()["error"]["code"] == "AGENT_PLATFORM_LOGIC"
    assert listed["A01"]["platform_logic"] is False and listed["A12"]["platform_logic"] is False
    for response in rejected:
        assert response.status_code == 409, response.text
        assert response.json()["error"]["code"] == "AGENT_PLATFORM_LOGIC"
    # 啟停照常可以改（平台邏輯階段不看啟停）
    assert disable.json()["data"]["status"] == "disabled"
    assert enable.status_code == 200 and enable.json()["data"]["status"] == "enabled"
    (rows,) = await _run(migrated_database, select(Agent.token_budget).where(Agent.code == "A10"))
    assert rows[0][0] == AGENTS_BY_CODE["A10"].token_budget  # 被拒絕的請求沒有改到資料
