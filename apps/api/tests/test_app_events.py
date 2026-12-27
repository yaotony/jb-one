"""應用事件（P6-a2 #68；ADR-0021）：runtime 在應用交易裡寫平台 `event_outbox`。

- 資料 CRUD 的 `record.created／updated／deleted`（沒有變更不發）。
- 交易一致性：業務 rollback 事件一起消失；寫完事件後連線回到應用請求角色。
- 權限邊界：`runtime` 只能 INSERT `record.*`／`approval.*`、屬於應用 Project 的事件；不能讀、改
  outbox，不能偽造平台事件或把副本塞給別的 Project 的流程（RLS，migration 0028）。
- 自動化流程的副本（同 api 的 `emit_event`）。
- 逾期提醒 `approval.overdue`（同一關只提醒一次、換關重新計時、可關閉、舊 schema 略過）。
- 內部介面「目前簽核人」。

端到端（假 n8n、假 SMTP）見 `test_app_events_e2e.py`。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import pytest
import sqlalchemy as sa

from jb_one_dsl import load_dsl
from jb_one_runtime import app_events
from jb_one_runtime.app_events import AppEvent, ApprovalRef, AppSource, RecordRef
from jb_one_runtime.approvals.overdue import scan_overdue
from jb_one_runtime.db import AppTarget, app_role_connection
from tests.conftest import ClientFactory
from tests.runtime_approval_helpers import ApprovalWorld, approval_dsl, approval_world
from tests.runtime_helpers import (
    RuntimeDb,
    dispose_runtime_app,
    execute,
    fetch_all,
    internal_headers,
    make_runtime_app,
    runtime_db,
)

pytestmark = pytest.mark.integration

__all__ = ["runtime_db"]


def _allow_delete(dsl: dict[str, Any]) -> None:
    for permission in dsl["permissions"]:
        if permission["role"] == "applicant":
            permission["actions"] = [*permission["actions"], "delete"]


@pytest.fixture
async def world(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory
) -> AsyncIterator[ApprovalWorld]:
    async with approval_world(
        runtime_db, redis_url, make_auth_client, dsl_transform=_allow_delete
    ) as w:
        yield w


def ok(response: Any) -> Any:
    assert response.status_code in (200, 201), response.text
    return response.json()["data"]


def _project_id(world: ApprovalWorld) -> uuid.UUID:
    return uuid.UUID(str(world.app.project["id"]))


async def _all_events(world: ApprovalWorld, record_id: str) -> list[dict[str, Any]]:
    rows = await fetch_all(
        world.db.database_url,
        "SELECT id, event_type, payload, target_flow_id FROM event_outbox "
        "WHERE payload->>'record_id' = $1 ORDER BY occurred_at, target_flow_id NULLS FIRST",
        record_id,
    )
    return [{**dict(row), "payload": json.loads(row["payload"])} for row in rows]


# ---- 資料 CRUD ----


async def test_crud_emits_record_events_without_field_values(world: ApprovalWorld) -> None:
    a1 = world.users["a1"]
    record_id = await world.create("a1", title="出差台中", estimated_hours="37.5")
    [created] = await world.outbox(record_id)
    assert created["event_type"] == "record.created" and created["actor_user_id"] == a1.id
    data = created["payload"]
    assert data["title"] == "出差台中" and data["applicant_id"] == str(a1.id)
    assert data["from_state"] is None and data["to_state"]["code"] == "draft"
    assert data["current_approver_ids"] == [] and data["transition"] is None
    assert data["entity"] == {"code": "work_request", "name": data["entity"]["name"]}
    assert "37.5" not in json.dumps(data)  # title 以外的欄位值不進事件

    # 沒有變更不發；有變更只列欄位代碼、不放值
    same = await world.call("a1", "PATCH", world.record(record_id), {"title": "出差台中"})
    assert same.status_code == 200, same.text
    assert [e["event_type"] for e in await world.outbox(record_id)] == ["record.created"]
    changed = await world.call(
        "a1", "PATCH", world.record(record_id), {"title": "出差台南", "estimated_hours": "38.5"}
    )
    assert changed.status_code == 200, changed.text
    events = await world.outbox(record_id)
    assert events[-1]["event_type"] == "record.updated"
    assert events[-1]["payload"]["changed_fields"] == ["title", "estimated_hours"]
    assert events[-1]["payload"]["title"] == "出差台南"
    assert "38.5" not in json.dumps(events[-1]["payload"])

    deleted = await world.call("a1", "DELETE", world.record(record_id))
    assert deleted.status_code == 200, deleted.text
    events = await world.outbox(record_id)
    assert [e["event_type"] for e in events] == [
        "record.created",
        "record.updated",
        "record.deleted",
    ]
    assert events[-1]["payload"]["to_state"] is None


async def test_failed_write_leaves_no_event(world: ApprovalWorld) -> None:
    """驗證失敗（422）的寫入：資料與事件都沒有。"""
    response = await world.call("a1", "POST", world.base(), {"title": ""})
    assert response.status_code == 422
    rows = await fetch_all(
        world.db.database_url,
        "SELECT count(*) AS n FROM event_outbox WHERE payload->'application'->>'code' = $1",
        world.app.code,
    )
    assert rows[0]["n"] == 0


# ---- 交易一致性與角色 ----


async def test_emit_shares_the_app_transaction_and_restores_role(
    world: ApprovalWorld, redis_url: str
) -> None:
    runtime_app = make_runtime_app(world.db, redis_url)
    engine = runtime_app.state.runtime_engine
    target = AppTarget(world.app.code, "test")
    source = AppSource(
        world.app.application_id,
        world.app.code,
        world.app.application["name"],
        target,
        load_dsl(approval_dsl(world.app.code)),
    )
    et_entity = next(e for e in source.dsl.entities if e.code == "work_request")

    def event(record_id: uuid.UUID) -> AppEvent:
        record = RecordRef(et_entity, None, record_id, "交易測試", world.users["a1"].id)
        return AppEvent(
            "record.created",
            app_events.payload(source, record, ApprovalRef()),
            datetime.now(UTC),
            world.users["a1"].id,
        )

    rolled_back = uuid.uuid4()
    try:
        with pytest.raises(RuntimeError, match="業務失敗"):
            async with app_role_connection(engine, target) as conn:
                await app_events.emit(conn, source, [event(rolled_back)])
                assert await conn.scalar(sa.text("SELECT current_user")) == target.request_role
                raise RuntimeError("業務失敗")
        assert await _all_events(world, str(rolled_back)) == []

        committed = uuid.uuid4()
        async with app_role_connection(engine, target) as conn:
            await app_events.emit(conn, source, [event(committed)])
            # 寫完事件後仍在應用角色：讀得到應用表、讀不到平台的 outbox
            assert await conn.scalar(sa.text("SELECT current_user")) == target.request_role
            await conn.execute(sa.text("SELECT count(*) FROM work_request"))
        [row] = await _all_events(world, str(committed))
        assert row["event_type"] == "record.created" and row["target_flow_id"] is None
    finally:
        await dispose_runtime_app(runtime_app)


async def test_runtime_role_cannot_forge_read_or_update_events(world: ApprovalWorld) -> None:
    project_id = _project_id(world)
    # 同 Project 但觸發型別不同、或不是 active 的流程：runtime 不能把副本塞給它
    mismatched, draft = uuid.uuid4(), uuid.uuid4()
    for flow_id, trigger, status in (
        (mismatched, "approval.completed", "active"),
        (draft, "approval.submitted", "draft"),
    ):
        await execute(
            world.db.database_url,
            "INSERT INTO automation_flows (id, project_id, name, trigger_event_type, status) "
            "VALUES ($1, $2, $3, $4, $5)",
            flow_id,
            project_id,
            f"guard-{flow_id.hex[:8]}",
            trigger,
            status,
        )
    conn = await asyncpg.connect(world.db.runtime_url.replace("+asyncpg", ""))
    insert = (
        "INSERT INTO event_outbox (id, event_type, occurred_at, project_id, payload, "
        "target_flow_id) VALUES ($1, $2, now(), $3, '{}'::jsonb, $4)"
    )
    try:
        # 合法：自己的應用 Project 的 approval.* 廣播
        await conn.execute(insert, uuid.uuid4(), "approval.submitted", project_id, None)
        for event_type, project, flow in (
            ("release.approved", project_id, None),  # 平台事件不能偽造
            ("specification.confirmed", project_id, None),
            ("approval.submitted", uuid.uuid4(), None),  # 不是任何應用的 Project
            ("approval.submitted", project_id, mismatched),  # 流程訂閱的不是這個型別
            ("approval.submitted", project_id, draft),  # 流程不是 active
        ):
            with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
                await conn.execute(insert, uuid.uuid4(), event_type, project, flow)
        for denied in (
            "SELECT * FROM event_outbox",
            "UPDATE event_outbox SET status = 'delivered'",
            "DELETE FROM event_outbox",
            "SELECT * FROM automation_flow_versions",
            "UPDATE automation_flows SET status = 'active'",
            "INSERT INTO event_outbox (event_type, occurred_at, status) "
            "VALUES ('approval.submitted', now(), 'delivered')",
        ):
            with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
                await conn.execute(denied)
    finally:
        await conn.close()
        await execute(
            world.db.database_url,
            "DELETE FROM automation_flows WHERE id = ANY($1::uuid[])",
            [mismatched, draft],
        )


# ---- 自動化流程的副本 ----


async def test_active_flows_get_copies(world: ApprovalWorld) -> None:
    project_id = _project_id(world)
    flows = {"active": uuid.uuid4(), "draft": uuid.uuid4(), "other_type": uuid.uuid4()}
    for name, (flow_id, trigger, status) in {
        "active": (flows["active"], "approval.submitted", "active"),
        "draft": (flows["draft"], "approval.submitted", "draft"),
        "other_type": (flows["other_type"], "approval.completed", "active"),
    }.items():
        await execute(
            world.db.database_url,
            "INSERT INTO automation_flows (id, project_id, name, trigger_event_type, status) "
            "VALUES ($1, $2, $3, $4, $5)",
            flow_id,
            project_id,
            f"{name}-{flow_id.hex[:8]}",
            trigger,
            status,
        )
    record_id = await world.create("a1")
    ok(await world.transition("a1", record_id, "submit"))
    rows = [e for e in await _all_events(world, record_id) if e["event_type"] != "record.created"]
    broadcast = next(r for r in rows if r["target_flow_id"] is None)
    [copy] = [r for r in rows if r["target_flow_id"] is not None]
    assert broadcast["event_type"] == copy["event_type"] == "approval.submitted"
    assert copy["target_flow_id"] == flows["active"]
    assert copy["payload"]["flow_id"] == str(flows["active"])
    assert copy["payload"]["source_event_id"] == str(broadcast["id"])
    assert {
        k: v for k, v in copy["payload"].items() if k not in ("flow_id", "source_event_id")
    } == (broadcast["payload"])


# ---- 逾期提醒 ----


async def _scan(world: ApprovalWorld, redis_url: str, hours_later: float, **kwargs: Any) -> int:
    runtime_app = make_runtime_app(world.db, redis_url)
    try:
        report = await scan_overdue(
            runtime_app.state.runtime_engine,
            runtime_app.state.dsl_cache,
            overdue_hours=kwargs.pop("overdue_hours", 24),
            now=datetime.now(UTC) + timedelta(hours=hours_later),
            **kwargs,
        )
    finally:
        await dispose_runtime_app(runtime_app)
    return report.events


async def test_overdue_reminds_once_per_step(world: ApprovalWorld, redis_url: str) -> None:
    pm, s1, s2 = world.users["pm"], world.users["s1"], world.users["s2"]
    record_id = await world.create("a1", estimated_hours="50")  # 主管 → 資訊部評估
    ok(await world.transition("a1", record_id, "submit"))

    assert await _scan(world, redis_url, 23) == 0  # 還沒到門檻
    assert await _scan(world, redis_url, 25, overdue_hours=0) == 0  # 0＝不提醒
    assert await _scan(world, redis_url, 25, environments=("production",)) == 0
    assert await _scan(world, redis_url, 25) == 1
    assert await _scan(world, redis_url, 26) == 0  # 同一關只提醒一次
    [overdue] = [e for e in await world.outbox(record_id) if e["event_type"] == "approval.overdue"]
    assert overdue["actor_user_id"] is None
    data = overdue["payload"]
    assert data["current_approver_ids"] == [str(pm.id)]
    assert data["applicant_id"] == str(world.users["a1"].id)
    assert data["step"]["code"] == "manager_approval" and data["overdue_hours"] == 24
    assert data["pending_since"] and data["to_state"]["code"] == "pending_manager"
    [instance] = await world.instances(record_id)
    marked = {
        r["approver_user_id"]: r["overdue_notified_at"] for r in await world.steps(instance["id"])
    }
    assert marked[pm.id] is not None

    # 換到下一關重新計時
    ok(await world.decide("pm", record_id, "approve"))
    assert await _scan(world, redis_url, 25) == 1
    events = [e for e in await world.outbox(record_id) if e["event_type"] == "approval.overdue"]
    assert len(events) == 2
    assert events[-1]["payload"]["current_approver_ids"] == sorted([str(s1.id), str(s2.id)])
    assert events[-1]["payload"]["step"]["code"] == "it_review"

    # 簽完就不再提醒
    ok(await world.decide("s1", record_id, "approve"))
    assert await _scan(world, redis_url, 72) == 0


async def test_overdue_skips_schema_without_v3_column(world: ApprovalWorld, redis_url: str) -> None:
    record_id = await world.create("a1")
    ok(await world.transition("a1", record_id, "submit"))
    await world.sql(f'ALTER TABLE "{world.schema}".approval_steps DROP COLUMN overdue_notified_at')
    assert await _scan(world, redis_url, 48) == 0
    assert [e["event_type"] for e in await world.outbox(record_id)] == [
        "record.created",
        "approval.submitted",
    ]


# ---- 內部介面：目前簽核人 ----


async def test_current_approvers_internal_endpoint(world: ApprovalWorld) -> None:
    pm = world.users["pm"]
    record_id = await world.create("a1")
    path = (
        f"/runtime/internal/apps/{world.app.code}/records/work_request/{record_id}"
        "/current-approvers"
    )
    # 要內部密鑰；使用者 token 不行
    assert (await world.client.get(path)).status_code == 401
    assert (await world.client.get(path, headers=world.headers("pm"))).status_code == 401

    empty = ok(await world.client.get(path, headers=internal_headers()))
    assert empty["instance_id"] is None and empty["approver_ids"] == []

    ok(await world.transition("a1", record_id, "submit"))
    data = ok(await world.client.get(path, headers=internal_headers()))
    assert data["approver_ids"] == [str(pm.id)] and data["instance_id"]

    ok(await world.decide("pm", record_id, "approve"))
    after = ok(await world.client.get(path, headers=internal_headers()))
    assert after["approver_ids"] == [] and after["instance_id"] is None

    missing = await world.client.get(
        path.replace(world.app.code, "nosuchapp"), headers=internal_headers()
    )
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "APP_NOT_FOUND"
    prod = await world.client.get(
        path, params={"environment": "production"}, headers=internal_headers()
    )
    assert prod.status_code == 404 and prod.json()["error"]["code"] == "APP_NOT_DEPLOYED"
    qa = await world.client.get(path, params={"environment": "qa"}, headers=internal_headers())
    assert qa.status_code == 422  # QA 環境不提供
    bad_entity = await world.client.get(
        path.replace("work_request", "Work-Request"), headers=internal_headers()
    )
    assert bad_entity.status_code == 404
