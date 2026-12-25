"""啟用／停用同步 n8n（#62）：推送內容、失敗時狀態不變、PUT 404 改建立、停用平台優先、一鍵停用。

n8n 是測試內的假 REST API（`FakeN8nApi`）；連真的 PostgreSQL／Redis。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app.models import AuditLog, AutomationFlowVersion, EventOutbox
from app.services import events
from app.services.automation_flows import FLOW_ID_PLACEHOLDER, SECRET_PLACEHOLDER
from tests.automation_helpers import (
    API_KEY,
    FLOWS,
    WEBHOOK,
    FlowWorld,
    definition,
    flow_world,
    project_flows,
)
from tests.conftest import ClientFactory
from tests.outbox_helpers import SECRET

pytestmark = pytest.mark.integration


@pytest.fixture
async def world(
    migrated_database: str, make_auth_client: ClientFactory
) -> AsyncIterator[FlowWorld]:
    async with flow_world(migrated_database, make_auth_client) as value:
        yield value


async def _audits(world: FlowWorld, action: str, resource_id: str) -> list[AuditLog]:
    async with world.factory() as session:
        return list(
            await session.scalars(
                select(AuditLog).where(
                    AuditLog.action == action, AuditLog.resource_id == resource_id
                )
            )
        )


async def test_activate_pushes_rewritten_workflow(world: FlowWorld) -> None:
    flow = await world.create_flow(world.owner, name="確認通知")
    response = await world.activate(flow["id"], world.owner)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["status"] == "active" and data["active_version"] == 1
    assert data["n8n_workflow_id"] == "wf1" and data["activated_at"] is not None
    assert data["next_run_at"] is None
    assert world.n8n.steps() == ["create", "activate"]
    assert world.n8n.active == {"wf1"}
    assert world.n8n.calls[0]["headers"]["x-n8n-api-key"] == API_KEY

    [body] = world.n8n.bodies("create")
    assert set(body) == {"name", "nodes", "connections", "settings"}
    assert body["name"] == f"jb-one｜{world.project['name']}｜確認通知"
    assert body["settings"] == {"executionOrder": "v1", "timezone": "Asia/Taipei"}
    trigger, code = body["nodes"]
    assert trigger["type"] == WEBHOOK
    assert trigger["parameters"]["path"] == f"jb-one-flows/{flow['id']}"
    assert trigger["parameters"]["httpMethod"] == "POST"
    assert trigger["webhookId"] == flow["id"]
    assert trigger["typeVersion"] == 2 and trigger["position"] == [100, 200]
    assert "credentials" not in trigger
    assert set(code) == {"id", "name", "type", "typeVersion", "position", "parameters"}
    assert code["id"] == str(uuid.uuid5(uuid.UUID(flow["id"]), "驗章"))
    assert code["typeVersion"] == 1 and code["position"] == [0, 0]
    assert SECRET in code["parameters"]["jsCode"] and flow["id"] in code["parameters"]["jsCode"]
    assert SECRET_PLACEHOLDER not in json.dumps(body)

    # 資料庫裡的定義仍然只有佔位，不含 secret
    async with world.factory() as session:
        stored = await session.scalar(
            select(AutomationFlowVersion.definition).where(
                AutomationFlowVersion.flow_id == uuid.UUID(flow["id"])
            )
        )
    dumped = json.dumps(stored, ensure_ascii=False)
    assert SECRET not in dumped and SECRET_PLACEHOLDER in dumped and FLOW_ID_PLACEHOLDER in dumped

    [audit] = await _audits(world, "automation.flow.activate", flow["id"])
    assert audit.details == {"version": 1, "n8n_workflow_id": "wf1"}


async def test_schedule_flow_gets_next_run_at(world: FlowWorld) -> None:
    flow = await world.active_flow(trigger_event_type=events.SCHEDULE_TICK, cron="*/5 * * * *")
    next_run = datetime.fromisoformat(flow["next_run_at"])
    assert next_run > datetime.now(UTC)
    assert next_run.minute % 5 == 0 and next_run.second == 0


async def test_secret_missing_keeps_placeholder(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    async with flow_world(migrated_database, make_auth_client, n8n_webhook_secret=None) as world:
        flow = await world.active_flow()
        [body] = world.n8n.bodies("create")
        assert SECRET_PLACEHOLDER in json.dumps(body)
        assert flow["status"] == "active"


async def test_n8n_failure_returns_502_and_keeps_state(world: FlowWorld) -> None:
    flow = await world.create_flow()
    world.n8n.fail["activate"] = 500
    response = await world.activate(flow["id"])
    assert response.status_code == 502, response.text
    error = response.json()["error"]
    assert error["code"] == "N8N_SYNC_FAILED"
    assert error["message"].startswith("n8n 同步失敗：n8n 回應 HTTP 500")
    assert error["details"] == [
        {"step": "activate", "status": 500, "message": "n8n 回應 HTTP 500：fake activate failure"}
    ]
    assert API_KEY not in response.text
    detail = (await world.admin.get(f"{FLOWS}/{flow['id']}")).json()["data"]
    assert detail["status"] == "draft" and detail["active_version"] is None
    assert detail["n8n_workflow_id"] == "wf1"  # 建好的 id 保留
    [audit] = await _audits(world, "automation.flow.activate_failed", flow["id"])
    assert audit.details["step"] == "activate" and audit.details["status"] == 500

    # 下次啟用改走更新
    world.n8n.fail.clear()
    response = await world.activate(flow["id"])
    assert response.status_code == 200, response.text
    assert world.n8n.steps() == ["create", "activate", "update", "activate"]


async def test_n8n_unreachable_returns_502(world: FlowWorld) -> None:
    flow = await world.create_flow()
    world.n8n.down = True
    response = await world.activate(flow["id"])
    assert response.status_code == 502
    assert response.json()["error"]["details"][0] == {
        "step": "create",
        "status": None,
        "message": "無法連線 n8n（ConnectError）",
    }


async def test_missing_api_key_returns_503(world: FlowWorld) -> None:
    flow = await world.create_flow()
    world.app.state.settings.n8n_api_key = None
    response = await world.activate(flow["id"])
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "N8N_NOT_CONFIGURED"
    assert world.n8n.calls == []


async def test_put_404_recreates_and_reactivate_uses_put(world: FlowWorld) -> None:
    flow = await world.active_flow()
    world.n8n.workflows.clear()  # 在 n8n 介面被刪掉了
    response = await world.owner.post(
        f"{FLOWS}/{flow['id']}/versions",
        {"definition": definition({"name": "結束", "type": "n8n-nodes-base.noOp"})},
    )
    assert response.status_code == 201
    response = await world.activate(flow["id"])
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["n8n_workflow_id"] == "wf2" and data["active_version"] == 2
    assert world.n8n.steps() == ["create", "activate", "update", "create", "activate"]

    response = await world.activate(flow["id"])
    assert response.status_code == 200
    assert world.n8n.steps()[-2:] == ["update", "activate"]


async def test_deactivate_success_and_idempotent(world: FlowWorld) -> None:
    flow = await world.active_flow()
    event_id = await world.emit_copy(flow["id"])
    response = await world.owner.post(f"{FLOWS}/{flow['id']}/deactivate", {})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["data"]["status"] == "disabled"
    assert body["meta"] == {"n8n_synced": True, "n8n_error": None}
    assert world.n8n.active == set()
    async with world.factory() as session:
        event = await session.get(EventOutbox, event_id)
        assert event is not None
        assert event.status == "failed" and event.last_error == "流程已停用，未投遞"
    [audit] = await _audits(world, "automation.flow.deactivate", flow["id"])
    assert audit.details["blocked_events"] == 1

    again = await world.owner.post(f"{FLOWS}/{flow['id']}/deactivate", {})
    assert again.status_code == 200
    assert len(await _audits(world, "automation.flow.deactivate", flow["id"])) == 1

    draft = await world.create_flow()
    response = await world.owner.post(f"{FLOWS}/{draft['id']}/deactivate", {})
    assert response.status_code == 409


async def test_deactivate_when_n8n_down_still_200(world: FlowWorld) -> None:
    flow = await world.active_flow()
    other = await world.active_flow()
    world.n8n.down = True
    response = await world.admin.post(f"{FLOWS}/{flow['id']}/deactivate", {})
    assert response.status_code == 200, response.text
    assert response.json()["data"]["status"] == "disabled"
    assert response.json()["meta"] == {
        "n8n_synced": False,
        "n8n_error": "無法連線 n8n（ConnectError）",
    }
    world.n8n.down = False
    world.app.state.settings.n8n_api_key = None
    response = await world.admin.post(f"{FLOWS}/{other['id']}/deactivate", {})
    assert response.json()["meta"] == {"n8n_synced": False, "n8n_error": "N8N_API_KEY 未設定"}


async def test_disable_all(world: FlowWorld) -> None:
    first = await world.active_flow()
    second = await world.active_flow(trigger_event_type=events.SCHEDULE_TICK, cron="0 9 * * *")
    draft = await world.create_flow()
    url = f"{project_flows(world.project_id)}/disable-all"

    for actor in (world.owner, world.member):
        response = await actor.post(url, {})
        assert response.status_code == 403, response.text

    world.n8n.fail["deactivate"] = 500
    response = await world.admin.post(url, {})
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["disabled_count"] == 2
    assert set(data["flow_ids"]) == {first["id"], second["id"]}
    assert {item["flow_id"] for item in data["n8n_failed"]} == {first["id"], second["id"]}
    for flow_id, status in (
        (first["id"], "disabled"),
        (second["id"], "disabled"),
        (draft["id"], "draft"),
    ):
        detail = (await world.admin.get(f"{FLOWS}/{flow_id}")).json()["data"]
        assert detail["status"] == status
        assert detail["next_run_at"] is None
    [audit] = await _audits(world, "automation.flows.disable_all", world.project_id)
    assert audit.resource_type == "project" and audit.details["disabled_count"] == 2

    response = await world.admin.post(url, {})
    assert response.json()["data"]["disabled_count"] == 0
