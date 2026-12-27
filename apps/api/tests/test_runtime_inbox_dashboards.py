"""我的待簽（應用內與跨應用 `me/inbox`）、應用 Dashboard、平台 Dashboard 數字、固定表升級。

#84。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from tests.application_helpers import dsl_for
from tests.conftest import ClientFactory
from tests.project_helpers import sign_in
from tests.runtime_approval_helpers import ApprovalWorld, approval_world
from tests.runtime_crud_helpers import deploy_crud, valid_work_request
from tests.runtime_helpers import (
    TEST_INTERNAL_SECRET,
    RuntimeDb,
    create_app_fixture,
    dispose_runtime_app,
    execute,
    fetch_all,
    internal_headers,
    make_runtime_app,
    post_deploy,
    runtime_db,
)

pytestmark = pytest.mark.integration

__all__ = ["runtime_db"]


@pytest.fixture
async def world(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory
) -> AsyncIterator[ApprovalWorld]:
    async with approval_world(runtime_db, redis_url, make_auth_client) as w:
        yield w


def ok(response: Any) -> Any:
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def submitted(world: ApprovalWorld, who: str, **fields: Any) -> str:
    record_id = await world.create(who, **fields)
    ok(await world.transition(who, record_id, "submit"))
    return record_id


# ---- 應用內的我的待簽 ----


async def test_inbox_only_contains_steps_waiting_for_me(world: ApprovalWorld) -> None:
    first = await submitted(world, "a1", title="第一張")
    second = await submitted(world, "a2", title="第二張")  # C 沒有主管 → 也是 pm
    big = await submitted(world, "a1", title="大案子", estimated_hours="80")
    draft = await world.create("a1", title="草稿")

    response = await world.inbox("pm")
    items = ok(response)
    assert response.json()["meta"] == {"total": 3}
    assert [i["record_id"] for i in items] == [first, second, big]  # 舊到新
    assert draft not in {i["record_id"] for i in items}
    item = items[0]
    assert item["entity"] == {"code": "work_request", "name": "需求單"}
    assert item["detail_page"] == "request_detail"
    assert item["state"] == {"code": "pending_manager", "name": "待主管核准"}
    assert item["transition"] == {"code": "submit", "name": "送出"}
    assert item["step"] == {"code": "manager_approval", "name": "主管核准"}
    assert item["requested_department"]["id"] == str(world.departments["P"])
    assert item["submitted_at"].endswith("+00:00") and item["pending_since"]
    assert "app" not in item

    # 還沒輪到的關卡不在待簽裡；輪到之後才出現
    assert ok(await world.inbox("s1")) == []
    ok(await world.decide("pm", big, "approve"))
    assert [i["record_id"] for i in ok(await world.inbox("s1"))] == [big]
    assert [i["record_id"] for i in ok(await world.inbox("pm"))] == [first, second]

    # 退回、核准之後就不在待簽
    ok(await world.decide("pm", first, "reject", "退回"))
    ok(await world.decide("pm", second, "approve"))
    assert ok(await world.inbox("pm")) == []
    # 一般員工沒有待簽
    assert ok(await world.inbox("a1")) == []


# ---- 應用 Dashboard ----


def _widget(data: dict[str, Any], code: str) -> dict[str, Any]:
    found: dict[str, Any] = next(w for w in data["widgets"] if w["code"] == code)
    return found


async def test_dashboard_empty_returns_zero(world: ApprovalWorld) -> None:
    data = ok(await world.call("s1", "GET", f"/runtime/apps/{world.app.code}/dashboards/overview"))
    assert data["code"] == "overview" and data["name"] == "需求總覽"
    assert _widget(data, "closed_this_month")["value"] == 0
    by_state = _widget(data, "by_state")
    assert [g["key"] for g in by_state["groups"]] == [
        "draft",
        "pending_manager",
        "pending_it_review",
        "returned",
        "pending_assignment",
        "assigned",
        "in_progress",
        "closed",
    ]
    assert {g["value"] for g in by_state["groups"]} == {0}
    assert by_state["groups"][0]["label"] == "草稿"
    assert _widget(data, "by_department")["groups"] == []


async def test_dashboard_respects_row_scope(world: ApprovalWorld) -> None:
    await world.create("a1")  # P
    await world.create("a1")  # P
    await submitted(world, "a2")  # C（pending_manager）
    await world.create("ax")  # X

    def path() -> str:
        return f"/runtime/apps/{world.app.code}/dashboards/overview"

    staff = ok(await world.call("s1", "GET", path()))  # it_staff：all
    states = {g["key"]: g["value"] for g in _widget(staff, "by_state")["groups"]}
    assert states["draft"] == 3 and states["pending_manager"] == 1
    departments = {
        g["key"]: (g["label"], g["value"]) for g in _widget(staff, "by_department")["groups"]
    }
    assert departments[str(world.departments["P"])][1] == 2
    assert departments[str(world.departments["C"])][1] == 1
    assert departments[str(world.departments["X"])][1] == 1
    assert all(label for label, _ in departments.values())  # 部門名稱
    # 依件數大到小
    assert _widget(staff, "by_department")["groups"][0]["key"] == str(world.departments["P"])

    manager = ok(await world.call("pm", "GET", path()))  # manager：department（P）
    states = {g["key"]: g["value"] for g in _widget(manager, "by_state")["groups"]}
    assert states["draft"] == 2 and states["pending_manager"] == 0
    assert [g["key"] for g in _widget(manager, "by_department")["groups"]] == [
        str(world.departments["P"])
    ]


async def test_dashboard_closed_this_month_and_sum(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory
) -> None:
    def transform(dsl: dict[str, Any]) -> None:
        dsl["dashboards"][0]["widgets"] += [
            {
                "code": "hours",
                "type": "sum",
                "title": "預估工時合計",
                "entity": "work_request",
                "field": "estimated_hours",
            },
            {
                "code": "hours_by_priority",
                "type": "group_by",
                "title": "各優先級工時",
                "entity": "work_request",
                "group_by": "priority",
                "aggregate": "sum",
                "field": "estimated_hours",
            },
        ]

    async with approval_world(
        runtime_db, redis_url, make_auth_client, dsl_transform=transform
    ) as w:
        record_id = await submitted(w, "a1", estimated_hours="12.5", priority="high")
        await w.create("a1", estimated_hours="3")
        ok(await w.decide("pm", record_id, "approve"))
        ok(
            await w.transition(
                "s1", record_id, "assign", {"values": {"assignee": str(w.users["s2"].id)}}
            )
        )
        ok(await w.transition("s1", record_id, "start"))
        ok(await w.transition("s1", record_id, "close", {"values": {"actual_hours": "1"}}))

        data = ok(await w.call("s1", "GET", f"/runtime/apps/{w.app.code}/dashboards/overview"))
        assert _widget(data, "closed_this_month")["value"] == 1
        assert _widget(data, "hours")["value"] == "15.5"  # decimal 依 scale 1
        by_priority = {g["key"]: g["value"] for g in _widget(data, "hours_by_priority")["groups"]}
        assert by_priority == {"low": "0.0", "normal": "3.0", "high": "12.5", "urgent": "0.0"}


async def test_dashboard_visibility(world: ApprovalWorld) -> None:
    base = f"/runtime/apps/{world.app.code}/dashboards"
    # 申請人看不到 dashboard 頁（roles: manager、it_staff）
    response = await world.call("a1", "GET", f"{base}/overview")
    assert response.status_code == 403 and response.json()["error"]["code"] == "FORBIDDEN"
    response = await world.call("s1", "GET", f"{base}/nothing")
    assert response.status_code == 404 and response.json()["error"]["code"] == "NOT_FOUND"


# ---- 跨應用的 me/inbox 與平台 Dashboard 數字 ----


async def test_me_inbox_aggregates_apps_and_dashboard_numbers(
    world: ApprovalWorld, make_auth_client: ClientFactory, redis_url: str
) -> None:
    # 第二個應用（同一批使用者）：同樣的 MVP DSL
    async with make_auth_client() as api_client:
        second = await create_app_fixture(api_client, world.db.database_url)
    await deploy_crud(world.client, world.db, second, dsl_for(second.code))
    a1 = world.headers("a1")
    response = await world.client.post(
        f"/runtime/apps/{second.code}/entities/work_request/records",
        params={"env": "test"},
        headers=a1,
        json=valid_work_request(title="第二個應用的需求"),
    )
    assert response.status_code == 201, response.text
    other_id = response.json()["data"]["id"]
    response = await world.client.post(
        f"/runtime/apps/{second.code}/entities/work_request/records/{other_id}/transitions/submit",
        params={"env": "test"},
        headers=a1,
        json={},
    )
    assert response.status_code == 200, response.text
    first_id = await submitted(world, "a1", title="第一個應用的需求")

    # runtime 內部介面：pm 在兩個應用各有一筆待簽
    internal = await world.client.get(
        f"/runtime/internal/users/{world.users['pm'].id}/inbox", headers=internal_headers()
    )
    summary = ok(internal)
    assert summary["pending_total"] == 2
    apps = {a["code"]: a for a in summary["apps"]}
    assert apps[world.app.code]["pending_count"] == 1 and apps[second.code]["pending_count"] == 1
    assert {r["code"] for r in apps[world.app.code]["roles"]} == {"applicant", "manager"}
    assert {r["code"] for r in apps[second.code]["roles"]} == {"applicant"}
    assert {i["record_id"] for i in summary["items"]} == {first_id, other_id}
    assert {i["app"]["code"] for i in summary["items"]} == {world.app.code, second.code}
    counts_only = ok(
        await world.client.get(
            f"/runtime/internal/users/{world.users['pm'].id}/inbox",
            params={"limit": 0},
            headers=internal_headers(),
        )
    )
    assert counts_only["items"] == [] and counts_only["pending_total"] == 2
    # 內部介面要密鑰；使用者 token 不行
    denied = await world.client.get(
        f"/runtime/internal/users/{world.users['pm'].id}/inbox", headers=world.headers("pm")
    )
    assert denied.status_code == 401

    # 平台 api：經 runtime 內部介面（api 本身不連應用 schema）
    runtime_app = make_runtime_app(world.db, redis_url)

    def configure(app: FastAPI) -> None:
        app.state.runtime_transport = httpx.ASGITransport(app=runtime_app)

    try:
        async with make_auth_client(
            configure=configure, runtime_internal_secret=TEST_INTERNAL_SECRET
        ) as client:
            pm = await sign_in(client, world.users["pm"])
            # 兩個應用都只部署到測試環境：明確查測試環境（P5-e1 #139 起待簽依環境分開；
            # 同一個資料庫裡別的測試發布過應用時，不指定環境會看正式環境）
            data = ok(await pm.get("/api/v1/me/inbox", environment="test"))
            assert data["environment"] == "test"
            assert data["pending_total"] == 2 and len(data["items"]) == 2
            assert {i["app"]["code"] for i in data["items"]} == {world.app.code, second.code}
            assert {i["detail_page"] for i in data["items"]} == {"request_detail"}
            limited = ok(await pm.get("/api/v1/me/inbox", limit=1, environment="test"))
            assert limited["pending_total"] == 2 and len(limited["items"]) == 1
            # Dashboard 的待簽與 me/inbox 不指定環境時看同一個環境；我的應用數兩邊一致
            default = ok(await pm.get("/api/v1/me/inbox"))
            summary_data = ok(await pm.get("/api/v1/dashboard/summary"))
            assert summary_data["approvals_waiting_me"] == default["pending_total"]
            assert summary_data["my_apps_count"] == data["my_apps_count"]
            # 我的應用：只部署到測試環境的應用要是 Project 成員才算
            before = data["my_apps_count"]
            for app in (world.app, second):
                await execute(
                    world.db.database_url,
                    "INSERT INTO project_members (project_id, user_id, role) "
                    "VALUES ($1, $2, 'member')",
                    uuid.UUID(str(app.project["id"])),
                    world.users["pm"].id,
                )
            after = ok(await pm.get("/api/v1/me/inbox", environment="test"))
            assert after["my_apps_count"] == before + 2

            a1_actor = await sign_in(client, world.users["a1"])
            assert ok(await a1_actor.get("/api/v1/me/inbox"))["pending_total"] == 0
            unauthenticated = await client.get("/api/v1/me/inbox")
            assert unauthenticated.status_code == 401
    finally:
        await dispose_runtime_app(runtime_app)


async def test_me_inbox_when_runtime_unavailable(
    world: ApprovalWorld, make_auth_client: ClientFactory
) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    def configure(app: FastAPI) -> None:
        app.state.runtime_transport = httpx.MockTransport(refuse)

    async with make_auth_client(
        configure=configure, runtime_internal_secret=TEST_INTERNAL_SECRET
    ) as client:
        pm = await sign_in(client, world.users["pm"])
        response = await pm.get("/api/v1/me/inbox")
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "RUNTIME_UNAVAILABLE"
        summary = ok(await pm.get("/api/v1/dashboard/summary"))
        assert "approvals_waiting_me" not in summary and "my_apps_count" not in summary

    async with make_auth_client() as client:  # 沒有設定 RUNTIME_INTERNAL_SECRET
        pm = await sign_in(client, world.users["pm"])
        response = await pm.get("/api/v1/me/inbox")
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "RUNTIME_NOT_CONFIGURED"


# ---- 固定表升級（v1 → v2） ----


async def test_redeploy_upgrades_v1_fixed_tables(world: ApprovalWorld) -> None:
    schema = world.schema
    url = world.db.database_url
    # 模擬 #84 之前部署的 schema：拿掉 v2 欄位、schema_meta 記 v1
    for table, column in (
        ("approval_instances", "target_state"),
        ("approval_steps", "approver_group"),
        ("approval_steps", "overdue_notified_at"),
        ("record_history", "transition"),
    ):
        await world.sql(f'ALTER TABLE "{schema}"."{table}" DROP COLUMN {column}')
    await world.sql("UPDATE <s>schema_meta SET runtime_schema_version = 1")
    [version] = await world.fetch("SELECT app_version_id FROM <s>schema_meta")

    response = await post_deploy(world.client, world.app.application_id, version["app_version_id"])
    data = ok(response)
    assert data["status"] == "applied"
    kinds = [op["kind"] for op in data["operations"]]
    assert set(kinds) == {"upgrade_fixed_table"}
    rows = await fetch_all(
        url,
        "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = $1",
        schema,
    )
    columns = {(r["table_name"], r["column_name"]) for r in rows}
    assert ("approval_instances", "target_state") in columns
    assert ("approval_steps", "approver_group") in columns
    assert ("approval_steps", "overdue_notified_at") in columns
    assert ("record_history", "transition") in columns
    [meta] = await world.fetch(
        "SELECT runtime_schema_version FROM <s>schema_meta ORDER BY id DESC LIMIT 1"
    )
    assert meta["runtime_schema_version"] == 3

    # 再部署同一版：已是最新 → noop
    again = ok(await post_deploy(world.client, world.app.application_id, version["app_version_id"]))
    assert again["status"] == "noop"
    # 升級後照常簽核
    await submitted(world, "a1")
