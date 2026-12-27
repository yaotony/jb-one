"""自動化流程 CRUD、版本、定義驗證、列表可見性（#62）。

連真的 PostgreSQL／Redis；n8n 是測試內的假 REST API（建立、修改不會碰 n8n）。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy import select

from app.models import AuditLog, AutomationFlow, AutomationFlowRun, AutomationFlowVersion
from app.services import events
from tests.automation_helpers import (
    CATALOG,
    EVENT_TRIGGER,
    FLOWS,
    WEBHOOK,
    FlowWorld,
    definition,
    flow_world,
    project_flows,
)
from tests.conftest import ClientFactory
from tests.project_helpers import PROJECTS, make_project

pytestmark = pytest.mark.integration


@pytest.fixture
async def world(
    migrated_database: str, make_auth_client: ClientFactory
) -> AsyncIterator[FlowWorld]:
    async with flow_world(migrated_database, make_auth_client) as value:
        yield value


async def _audit(world: FlowWorld, action: str, resource_id: str) -> list[AuditLog]:
    async with world.factory() as session:
        return list(
            await session.scalars(
                select(AuditLog).where(
                    AuditLog.action == action, AuditLog.resource_id == resource_id
                )
            )
        )


async def test_catalog_lists_event_types_and_nodes(world: FlowWorld) -> None:
    response = await world.member.get(CATALOG)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    labels = {item["code"]: item["label"] for item in data["event_types"]}
    assert labels == {
        "specification.confirmed": "規格文件確認",
        "agent_task.completed": "AI 任務完成",
        "agent_task.failed": "AI 任務失敗",
        "schedule.tick": "排程",
        # 發布（P5-e2 #77）
        "release.requested": "發布申請",
        "release.approved": "發布核准",
        "release.rejected": "發布退回",
        "release.deployed": "發布完成",
        "release.failed": "發布失敗",
        "deployment.rolled_back": "正式環境回復",
        # QA（#152）
        "qa.completed": "QA 執行完成",
        # 應用的資料與簽核（P6-a2 #68）
        "record.created": "資料新增",
        "record.updated": "資料修改",
        "record.deleted": "資料刪除",
        "record.transitioned": "資料狀態變更",
        "record.closed": "資料結案",
        "approval.submitted": "送出簽核",
        "approval.approved": "簽核核准",
        "approval.rejected": "簽核退回",
        "approval.returned": "退回補件",
        "approval.completed": "簽核完成",
        "approval.overdue": "簽核逾期提醒",
    }
    assert set(data["trigger_node_types"]) == {WEBHOOK, EVENT_TRIGGER}
    assert "n8n-nodes-base.code" in data["allowed_node_types"]
    assert data["schedule_timezone"] == "Asia/Taipei"


async def test_create_makes_draft_v1_and_new_version_keeps_v1(world: FlowWorld) -> None:
    flow = await world.create_flow(world.owner, name="確認通知", note="第一版")
    assert flow["status"] == "draft" and flow["source"] == "manual"
    assert flow["current_version"] == 1 and flow["active_version"] is None
    assert flow["project"] == {"id": world.project_id, "name": world.project["name"]}
    assert flow["can_manage"] is True and flow["last_run"] is None
    assert flow["created_by"]["id"] == str(world.owner.id)
    [audit] = await _audit(world, "automation.flow.create", flow["id"])
    assert audit.details["node_types"] == ["n8n-nodes-base.code", WEBHOOK]

    v1 = (await world.owner.get(f"{FLOWS}/{flow['id']}/versions/1")).json()["data"]
    # 只留 nodes、connections、settings
    assert set(v1["definition"]) == {"nodes", "connections", "settings"}
    assert v1["node_types"] == ["n8n-nodes-base.code", WEBHOOK]
    assert v1["note"] == "第一版" and v1["node_count"] == 2

    new_definition = definition({"name": "結束", "type": "n8n-nodes-base.noOp"})
    response = await world.owner.post(
        f"{FLOWS}/{flow['id']}/versions", {"definition": new_definition, "note": "加結束"}
    )
    assert response.status_code == 201, response.text
    assert response.json()["data"]["version"] == 2
    assert len(response.json()["data"]["definition"]["nodes"]) == 3

    versions = (await world.member.get(f"{FLOWS}/{flow['id']}/versions")).json()["data"]
    assert [item["version"] for item in versions] == [2, 1]
    assert "definition" not in versions[0]
    again = (await world.owner.get(f"{FLOWS}/{flow['id']}/versions/1")).json()["data"]
    assert again["definition"] == v1["definition"]
    detail = (await world.owner.get(f"{FLOWS}/{flow['id']}")).json()["data"]
    assert detail["current_version"] == 2 and detail["status"] == "draft"
    missing = await world.owner.get(f"{FLOWS}/{flow['id']}/versions/9")
    assert missing.status_code == 404
    assert await _audit(world, "automation.flow.version.create", flow["id"])


async def test_cron_validation_on_create_and_patch(world: FlowWorld) -> None:
    for cron in ("0 9 * *", "0 0 9 * * *", "@daily", "0 9 * JAN *", "61 * * * *"):
        response = await world.owner.post(
            project_flows(world.project_id),
            {
                "name": f"排程 {cron}",
                "trigger_event_type": events.SCHEDULE_TICK,
                "cron": cron,
                "definition": definition(),
            },
        )
        assert response.status_code == 422, (cron, response.text)
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"
        assert "5 個欄位" in response.json()["error"]["message"]

    missing = await world.create_flow(trigger_event_type=events.SCHEDULE_TICK, expect=422)
    assert missing["error"]["code"] == "VALIDATION_ERROR"
    extra = await world.create_flow(cron="0 9 * * *", expect=422)
    assert extra["error"]["message"] == "只有排程觸發可以設定 cron"
    unknown = await world.create_flow(trigger_event_type="user.created", expect=422)
    assert "不支援的觸發事件型別" in unknown["error"]["message"]

    flow = await world.create_flow(trigger_event_type=events.SCHEDULE_TICK, cron="  0   9 * * 1-5 ")
    assert flow["cron"] == "0 9 * * 1-5"
    url = f"{FLOWS}/{flow['id']}"
    for cron in ("0 9 * *", "0 0 9 * * *", "@daily"):
        response = await world.owner.patch(url, {"cron": cron})
        assert response.status_code == 422, (cron, response.text)
    response = await world.owner.patch(url, {"cron": "*/15 * * * *", "description": "每 15 分"})
    assert response.status_code == 200, response.text
    assert response.json()["data"]["cron"] == "*/15 * * * *"
    [audit] = await _audit(world, "automation.flow.update", flow["id"])
    assert audit.details["fields"] == ["cron", "description"]

    # 改成非排程：cron 自動清空；非排程帶 cron 422
    response = await world.owner.patch(url, {"trigger_event_type": events.AGENT_TASK_FAILED})
    assert response.status_code == 200, response.text
    assert response.json()["data"]["cron"] is None
    response = await world.owner.patch(url, {"cron": "0 9 * * *"})
    assert response.status_code == 422
    response = await world.owner.patch(url, {"trigger_event_type": events.SCHEDULE_TICK})
    assert response.status_code == 422  # 改成排程但沒給 cron


async def test_node_whitelist_lists_every_violation(world: FlowWorld) -> None:
    bad = definition(
        {"name": "跑指令", "type": "n8n-nodes-base.executeCommand"},
        {"name": "打 API", "type": "n8n-nodes-base.httpRequest"},
    )
    body = await world.create_flow(definition=bad, expect=422)
    assert body["error"]["code"] == "AUTOMATION_NODE_NOT_ALLOWED"
    assert body["error"]["details"] == [
        {"name": "跑指令", "type": "n8n-nodes-base.executeCommand"},
        {"name": "打 API", "type": "n8n-nodes-base.httpRequest"},
    ]
    flow = await world.create_flow()
    response = await world.admin.post(f"{FLOWS}/{flow['id']}/versions", {"definition": bad})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "AUTOMATION_NODE_NOT_ALLOWED"


async def test_code_node_rejects_python(world: FlowWorld) -> None:
    """Code 節點只准 JavaScript：Python（Pyodide）有 CVE-2025-68668，平台固定在 n8n 1.x。"""
    for language in ("python", "pythonNative"):
        bad = definition(
            {
                "name": "算一下",
                "type": "n8n-nodes-base.code",
                "parameters": {"language": language, "pythonCode": "return []"},
            }
        )
        body = await world.create_flow(definition=bad, expect=422)
        assert body["error"]["code"] == "AUTOMATION_NODE_NOT_ALLOWED"
        assert body["error"]["details"] == [
            {
                "name": "算一下",
                "type": "n8n-nodes-base.code",
                "language": language,
                "problem": "Code 節點只允許 JavaScript",
            }
        ]
    ok = definition(
        {
            "name": "算一下",
            "type": "n8n-nodes-base.code",
            "parameters": {"language": "javaScript", "jsCode": "return $input.all();"},
        }
    )
    await world.create_flow(definition=ok)


async def test_definition_structure_and_trigger_count(world: FlowWorld) -> None:
    no_trigger = {
        "nodes": [{"name": "結束", "type": "n8n-nodes-base.noOp"}],
        "connections": {},
    }
    body = await world.create_flow(definition=no_trigger, expect=422)
    assert body["error"]["code"] == "AUTOMATION_DEFINITION_INVALID"
    assert body["error"]["message"] == "需要剛好一個觸發節點（Webhook 或平台事件觸發）"

    two = definition({"name": "另一個觸發", "type": EVENT_TRIGGER})
    body = await world.create_flow(definition=two, expect=422)
    assert body["error"]["code"] == "AUTOMATION_DEFINITION_INVALID"

    cases: list[Any] = [
        "not an object",
        {"nodes": [], "connections": {}},
        {"nodes": [{"name": "a", "type": WEBHOOK}], "connections": []},
        {"nodes": [{"name": "a", "type": WEBHOOK}, "x"], "connections": {}},
        {
            "nodes": [{"name": "a", "type": WEBHOOK}, {"name": "a", "type": WEBHOOK}],
            "connections": {},
        },
        {"nodes": [{"name": "", "type": WEBHOOK}], "connections": {}},
    ]
    for case in cases:
        body = await world.create_flow(definition=case, expect=422)
        assert body["error"]["code"] == "AUTOMATION_DEFINITION_INVALID", case
        assert body["error"]["details"], case
    duplicate = await world.create_flow(
        definition={
            "nodes": [{"name": "a", "type": WEBHOOK}, {"name": "a", "type": "n8n-nodes-base.set"}],
            "connections": {},
        },
        expect=422,
    )
    assert duplicate["error"]["details"] == [{"index": 1, "problem": "節點名稱「a」重複"}]


async def test_duplicate_name_conflicts(world: FlowWorld) -> None:
    await world.create_flow(name="同名")
    body = await world.create_flow(name="同名", expect=409)
    assert body["error"]["code"] == "CONFLICT"
    other = await world.create_flow(name="另一個")
    response = await world.admin.patch(f"{FLOWS}/{other['id']}", {"name": "同名"})
    assert response.status_code == 409


async def test_delete_only_draft_or_disabled(world: FlowWorld) -> None:
    draft = await world.create_flow()
    response = await world.owner.delete(f"{FLOWS}/{draft['id']}")
    assert response.status_code == 200, response.text
    assert (await world.owner.get(f"{FLOWS}/{draft['id']}")).status_code == 404

    active = await world.active_flow()
    run = await world.failed_run(active["id"])
    response = await world.admin.delete(f"{FLOWS}/{active['id']}")
    assert response.status_code == 409
    assert response.json()["error"]["message"] == "流程啟用中，請先停用再刪除"
    assert (await world.admin.post(f"{FLOWS}/{active['id']}/deactivate", {})).status_code == 200
    response = await world.admin.delete(f"{FLOWS}/{active['id']}")
    assert response.status_code == 200, response.text
    assert "delete" in world.n8n.steps()
    [audit] = await _audit(world, "automation.flow.delete", active["id"])
    assert audit.details == {"name": active["name"], "status": "disabled", "n8n_deleted": True}
    async with world.factory() as session:
        flow_id = uuid.UUID(active["id"])
        assert await session.get(AutomationFlow, flow_id) is None
        assert not list(
            await session.scalars(
                select(AutomationFlowVersion).where(AutomationFlowVersion.flow_id == flow_id)
            )
        )
        assert await session.get(AutomationFlowRun, uuid.UUID(run["run_id"])) is None


async def test_archived_project_blocks_writes(world: FlowWorld) -> None:
    flow = await world.create_flow()
    active = await world.active_flow()
    response = await world.owner.delete(f"{PROJECTS}/{world.project_id}")
    assert response.status_code == 200, response.text
    url = f"{FLOWS}/{flow['id']}"
    attempts = [
        await world.owner.post(
            project_flows(world.project_id),
            {"name": "x", "trigger_event_type": "agent_task.failed", "definition": definition()},
        ),
        await world.owner.patch(url, {"name": "改名"}),
        await world.owner.post(f"{url}/versions", {"definition": definition()}),
        await world.activate(flow["id"]),
    ]
    for response in attempts:
        assert response.status_code == 409, response.text
        assert response.json()["error"]["message"] == "已封存的專案不能變更自動化流程"
    # 停用、刪除不受封存影響（止血與清理）
    assert (await world.admin.post(f"{FLOWS}/{active['id']}/deactivate", {})).status_code == 200
    assert (await world.owner.delete(url)).status_code == 200


async def test_list_filters_and_visibility(world: FlowWorld) -> None:
    mine = await world.create_flow(name="確認通知")
    schedule = await world.create_flow(
        name="每日報表", trigger_event_type=events.SCHEDULE_TICK, cron="0 9 * * *"
    )
    other_project = await make_project(world.outsider, "別人的專案")
    hidden = await world.create_flow(project_id=str(other_project["id"]), name="看不到")

    member_ids = {
        item["id"] for item in (await world.member.get(FLOWS, page_size=100)).json()["data"]
    }
    assert {mine["id"], schedule["id"]} <= member_ids
    assert hidden["id"] not in member_ids
    assert (await world.member.get(f"{FLOWS}/{hidden['id']}")).status_code == 404
    response = await world.member.get(project_flows(str(other_project["id"])))
    assert response.status_code == 404

    admin_ids = {
        item["id"] for item in (await world.admin.get(FLOWS, page_size=100)).json()["data"]
    }
    assert {mine["id"], schedule["id"], hidden["id"]} <= admin_ids

    scoped = await world.member.get(project_flows(world.project_id))
    assert scoped.status_code == 200
    assert {item["id"] for item in scoped.json()["data"]} == {mine["id"], schedule["id"]}
    assert scoped.json()["meta"]["total"] == 2
    assert scoped.json()["meta"]["schedule_timezone"] == "Asia/Taipei"
    items = scoped.json()["data"]
    assert all(item["can_manage"] is False for item in items)

    by_trigger = await world.member.get(
        project_flows(world.project_id), trigger_event_type=events.SCHEDULE_TICK
    )
    assert [item["id"] for item in by_trigger.json()["data"]] == [schedule["id"]]
    scheduled = await world.member.get(FLOWS, project_id=world.project_id, has_schedule="true")
    assert [item["id"] for item in scheduled.json()["data"]] == [schedule["id"]]
    drafts = await world.member.get(FLOWS, project_id=world.project_id, status="active")
    assert drafts.json()["data"] == []


async def test_list_shows_last_run_without_n_plus_one(world: FlowWorld) -> None:
    flow = await world.active_flow()
    first = await world.failed_run(flow["id"])
    second = await world.failed_run(flow["id"])
    items = (await world.owner.get(project_flows(world.project_id))).json()["data"]
    [item] = [entry for entry in items if entry["id"] == flow["id"]]
    assert item["last_run"]["id"] == second["run_id"] != first["run_id"]
    assert item["last_run"]["status"] == "failed"
