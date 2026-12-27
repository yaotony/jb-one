"""Workflow Agent 的流程草稿（P6-g2 #72）：寫入規則、確認啟用（綁定外部連線）、權限。

`save_agent_drafts` 直接用資料庫 session 呼叫（worker 走同一個函式）；確認啟用走 API，n8n 是測試內的
假 REST API（`FakeN8nApi`）。連真的 PostgreSQL／Redis。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy import select

from app.models import (
    AuditLog,
    AutomationFlow,
    AutomationFlowVersion,
    ExternalConnection,
    ExternalConnectionProject,
)
from app.services.automation_drafts import (
    AutomationDraftError,
    pending_connection_keys,
    save_agent_drafts,
)
from app.services.automation_flows import ALLOWED_NODE_TYPES, CODE_NODE
from jb_one_agents.agents.workflow.automation import (
    AGENT_NODE_TYPES,
    COMPILED_NODE_TYPES,
    FlowDraft,
    SavedFlow,
    compile_flow,
    sample_automation_fragment,
)
from tests.automation_helpers import FLOWS, FlowWorld, flow_world
from tests.conftest import ClientFactory

pytestmark = pytest.mark.integration

APP_CODE = "demo_app"


@pytest.fixture
async def world(
    migrated_database: str, make_auth_client: ClientFactory
) -> AsyncIterator[FlowWorld]:
    async with flow_world(migrated_database, make_auth_client) as value:
        yield value


def _drafts(**kwargs: Any) -> list[FlowDraft]:
    return [
        FlowDraft(
            key=spec["key"],
            name=spec["name"],
            description=spec["description"],
            trigger_event_type=spec["trigger"]["event_type"],
            cron=spec["trigger"].get("cron"),
            definition=compile_flow(spec, app_code=APP_CODE),
            spec=spec,
            note="AI 產生（Workflow Agent）",
        )
        for spec in sample_automation_fragment(**kwargs)["flows"]
    ]


async def _save(world: FlowWorld, drafts: list[FlowDraft]) -> list[SavedFlow]:
    async with world.factory() as session:
        saved = await save_agent_drafts(
            session,
            project_id=uuid.UUID(world.project_id),
            drafts=drafts,
            created_by=world.owner.id,
            source_task_id=None,
        )
        await session.commit()
    return saved


async def _flow(world: FlowWorld, flow_id: uuid.UUID) -> AutomationFlow:
    async with world.factory() as session:
        flow = await session.get(AutomationFlow, flow_id)
        assert flow is not None
        return flow


async def _versions(world: FlowWorld, flow_id: uuid.UUID) -> list[AutomationFlowVersion]:
    async with world.factory() as session:
        return list(
            await session.scalars(
                select(AutomationFlowVersion)
                .where(AutomationFlowVersion.flow_id == flow_id)
                .order_by(AutomationFlowVersion.version)
            )
        )


async def _connection(
    world: FlowWorld, type_: str, *, allowed: bool = True, status: str = "active"
) -> uuid.UUID:
    connection_id = uuid.uuid4()
    async with world.factory() as session:
        session.add(
            ExternalConnection(
                id=connection_id,
                name=f"{type_}-{connection_id.hex[:6]}",
                type=type_,
                config={},
                status=status,
            )
        )
        await session.flush()
        if allowed:
            session.add(
                ExternalConnectionProject(
                    connection_id=connection_id, project_id=uuid.UUID(world.project_id)
                )
            )
        await session.commit()
    return connection_id


def _by_key(saved: list[SavedFlow], key: str) -> SavedFlow:
    return next(s for s in saved if s.key == key)


# ---- 白名單對齊 ----


def test_agent_whitelist_is_a_subset_without_code_node() -> None:
    assert COMPILED_NODE_TYPES <= ALLOWED_NODE_TYPES
    assert CODE_NODE not in COMPILED_NODE_TYPES and CODE_NODE not in AGENT_NODE_TYPES
    assert "n8n-nodes-base.webhook" not in COMPILED_NODE_TYPES


# ---- 寫入草稿 ----


async def test_save_creates_drafts_and_versions_by_agent_key(world: FlowWorld) -> None:
    # 手動流程佔用了同名：AI 的流程加「（AI）」
    await world.create_flow(world.owner, name="簽核逾期提醒")
    saved = await _save(world, _drafts())
    assert [s.change for s in saved] == ["created"] * 4
    overdue = _by_key(saved, "approval_overdue_reminder")
    assert overdue.name == "簽核逾期提醒（AI）"
    flow = await _flow(world, overdue.id)
    assert (flow.status, flow.source, flow.agent_key) == ("draft", "agent", overdue.key)
    assert flow.created_by == world.owner.id and flow.n8n_workflow_id is None
    assert flow.agent_spec is not None and flow.agent_spec["connections"][0]["key"] == "mail"
    [version] = await _versions(world, flow.id)
    assert pending_connection_keys(version.definition) == ["mail"]
    assert set(version.node_types) <= COMPILED_NODE_TYPES
    async with world.factory() as session:
        audits = list(
            await session.scalars(
                select(AuditLog).where(
                    AuditLog.action == "automation.flow.create",
                    AuditLog.resource_id == str(flow.id),
                )
            )
        )
    assert len(audits) == 1 and audits[0].details["source"] == "agent"

    # 再交一次：沒變的不產新版本；逾期提醒加了「三天後再提醒」→ v2
    again = await _save(world, _drafts(remind_again_days=3))
    assert _by_key(again, "approval_overdue_reminder").change == "updated"
    assert _by_key(again, "approval_overdue_reminder").version == 2
    assert {s.change for s in again if s.key != "approval_overdue_reminder"} == {"unchanged"}
    assert len(await _versions(world, flow.id)) == 2
    spec = (await _flow(world, flow.id)).agent_spec
    assert spec is not None and spec["nodes"][2]["name"] == "等待 3 天"


async def test_active_flow_keeps_its_trigger(world: FlowWorld) -> None:
    saved = await _save(world, _drafts())
    report = _by_key(saved, "monthly_department_report")
    async with world.factory() as session:
        flow = await session.get(AutomationFlow, report.id)
        assert flow is not None
        flow.status = "active"
        flow.active_version = 1
        await session.commit()
    drafts = _drafts()
    changed = next(d for d in drafts if d.key == report.key)
    changed.spec["trigger"]["cron"] = "0 9 1 * *"
    drafts[drafts.index(changed)] = FlowDraft(
        **{**changed.__dict__, "cron": "0 9 1 * *"}  # 只改排程
    )
    again = _by_key(await _save(world, drafts), report.key)
    assert again.trigger_kept is True and again.change == "unchanged"
    assert (await _flow(world, report.id)).cron == "0 8 1 * *"


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (
            lambda d: d.definition["nodes"].append(
                {"name": "程式", "type": CODE_NODE, "parameters": {"jsCode": "return []"}}
            ),
            "Agent 不能使用的節點",
        ),
        (lambda d: d.definition["nodes"].pop(0), "沒有通過平台驗證"),
    ],
)
async def test_save_rejects_definitions_outside_the_platform_rules(
    world: FlowWorld, mutate: Any, message: str
) -> None:
    drafts = _drafts()
    mutate(drafts[0])
    with pytest.raises(AutomationDraftError, match=message):
        await _save(world, drafts)
    async with world.factory() as session:
        rows = await session.scalars(
            select(AutomationFlow).where(AutomationFlow.project_id == uuid.UUID(world.project_id))
        )
        assert list(rows) == []  # 整批不寫


async def test_save_rejects_bad_cron_and_unknown_event(world: FlowWorld) -> None:
    drafts = _drafts()
    report = next(d for d in drafts if d.key == "monthly_department_report")
    bad = FlowDraft(**{**report.__dict__, "cron": "every day"})
    with pytest.raises(AutomationDraftError, match="沒有通過平台驗證"):
        await _save(world, [bad])
    unknown = FlowDraft(**{**drafts[0].__dict__, "trigger_event_type": "approval.exploded"})
    with pytest.raises(AutomationDraftError, match="不存在"):
        await _save(world, [unknown])


# ---- 確認啟用 ----


async def test_flow_data_shows_agent_info(world: FlowWorld) -> None:
    saved = await _save(world, _drafts())
    response = await world.owner.get(f"{FLOWS}/{_by_key(saved, 'monthly_department_report').id}")
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["source"] == "agent" and data["status"] == "draft"
    agent = data["agent"]
    assert agent["key"] == "monthly_department_report"
    assert agent["connections"] == [{"key": "mail", "type": "smtp", "purpose": "寄送通知信"}]
    assert agent["manual_inputs"][0]["item"].startswith("確認主管")
    manual = await world.create_flow(world.owner)
    assert manual["agent"] is None and manual["source_task_id"] is None


async def test_confirm_requires_connection_then_binds_single_candidate(world: FlowWorld) -> None:
    saved = await _save(world, _drafts())
    flow_id = _by_key(saved, "approval_overdue_reminder").id
    url = f"{FLOWS}/{flow_id}/confirm"

    # 沒有可用的 SMTP 連線：409，details 列出缺的連線、沒有候選
    response = await world.owner.post(url, {})
    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "AUTOMATION_CONNECTION_REQUIRED"
    assert error["details"] == [
        {"key": "mail", "type": "smtp", "purpose": "寄送通知信", "candidates": []}
    ]
    # 「啟用」也擋（還有佔位就不能推送）
    response = await world.activate(str(flow_id), world.owner)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "AUTOMATION_CONNECTION_REQUIRED"
    assert world.n8n.calls == []

    # 不能用的連線：沒允許這個專案、停用、類型不符 → 不算候選
    await _connection(world, "smtp", allowed=False)
    await _connection(world, "smtp", status="disabled")
    await _connection(world, "teams_webhook")
    response = await world.owner.post(url, {})
    assert response.status_code == 409
    assert response.json()["error"]["details"][0]["candidates"] == []

    # 剛好一條可用：自動綁定 → 新版本（換掉佔位）→ 推送並啟用
    smtp = await _connection(world, "smtp")
    response = await world.owner.post(url, {})
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["status"] == "active" and data["current_version"] == data["active_version"] == 2
    assert world.n8n.steps() == ["create", "activate"]
    [body] = world.n8n.bodies("create")
    pushed = json.dumps(body, ensure_ascii=False)
    assert str(smtp) in pushed and "__JB_ONE_CONNECTION_" not in pushed
    v1, v2 = await _versions(world, flow_id)
    assert pending_connection_keys(v1.definition) == ["mail"]
    assert pending_connection_keys(v2.definition) == [] and v2.note == "確認啟用：綁定外部連線"
    assert v2.created_by == world.owner.id
    flow = await _flow(world, flow_id)
    assert flow.agent_spec is not None
    assert flow.agent_spec["connections"][0]["connection_id"] == str(smtp)

    # Agent 重新產生同樣的流程：沿用綁好的連線，不多一版
    again = await _save(world, _drafts())
    assert _by_key(again, "approval_overdue_reminder").change == "unchanged"
    # 修改（三天後再提醒）：新版本直接帶綁好的連線，「啟用新版本」不用再選
    revised = _by_key(await _save(world, _drafts(remind_again_days=3)), "approval_overdue_reminder")
    assert (revised.change, revised.version, revised.status) == ("updated", 3, "active")
    v3 = (await _versions(world, flow_id))[-1]
    assert pending_connection_keys(v3.definition) == []
    assert str(smtp) in json.dumps(v3.definition)
    response = await world.activate(str(flow_id), world.owner)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["active_version"] == 3


async def test_confirm_with_several_candidates_needs_a_choice(world: FlowWorld) -> None:
    saved = await _save(world, _drafts())
    flow_id = _by_key(saved, "notify_applicant_on_approved").id  # 要 smtp 與 teams_webhook
    url = f"{FLOWS}/{flow_id}/confirm"
    first = await _connection(world, "smtp")
    second = await _connection(world, "smtp")
    teams = await _connection(world, "teams_webhook")
    other = await _connection(world, "smtp", allowed=False)

    response = await world.owner.post(url, {})
    assert response.status_code == 409
    [detail] = response.json()["error"]["details"]  # teams 只有一條，自動綁定；smtp 要選
    assert detail["key"] == "mail"
    assert {c["id"] for c in detail["candidates"]} == {str(first), str(second)}

    # 指定沒允許這個專案的連線：422；不存在的 key：422
    response = await world.owner.post(url, {"connections": {"mail": str(other)}})
    assert response.status_code == 422, response.text
    response = await world.owner.post(url, {"connections": {"ghost": str(first)}})
    assert response.status_code == 422, response.text

    response = await world.owner.post(url, {"connections": {"mail": str(second)}})
    assert response.status_code == 200, response.text
    [body] = world.n8n.bodies("create")
    pushed = json.dumps(body)
    assert str(second) in pushed and str(teams) in pushed and str(first) not in pushed


async def test_confirm_permissions_and_manual_flows(world: FlowWorld) -> None:
    saved = await _save(world, _drafts())
    await _connection(world, "smtp")
    url = f"{FLOWS}/{_by_key(saved, 'notify_manager_on_submit').id}/confirm"
    # 一般成員：看得到但不能管理；非成員：404
    assert (await world.member.post(url, {})).status_code == 403
    assert (await world.outsider.post(url, {})).status_code == 404
    # 手動建立的流程不走確認
    manual = await world.create_flow(world.owner)
    response = await world.owner.post(f"{FLOWS}/{manual['id']}/confirm", {})
    assert response.status_code == 409 and response.json()["error"]["code"] == "CONFLICT"
    # owner 確認成功；IT Admin 也可以
    assert (await world.owner.post(url, {})).status_code == 200
    other = f"{FLOWS}/{_by_key(saved, 'approval_overdue_reminder').id}/confirm"
    assert (await world.admin.post(other, {})).status_code == 200
