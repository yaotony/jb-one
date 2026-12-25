"""執行回報與重跑（#62）：HMAC 驗章、upsert（同 execution id 只更新同筆、終態不回 running）、
failed 寫稽核；重跑發新的副本事件並建立 queued 執行紀錄，之後的回報更新那一筆。
"""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy import delete, select

from app.models import AuditLog, AutomationFlowRun, EventOutbox
from app.services import events
from tests.automation_helpers import (
    FLOWS,
    FlowWorld,
    flow_world,
    rerun_url,
    send_report,
)
from tests.conftest import ClientFactory

pytestmark = pytest.mark.integration


@pytest.fixture
async def world(
    migrated_database: str, make_auth_client: ClientFactory
) -> AsyncIterator[FlowWorld]:
    async with flow_world(migrated_database, make_auth_client) as value:
        yield value


async def _runs(world: FlowWorld, flow_id: str) -> list[dict[str, Any]]:
    response = await world.owner.get(f"{FLOWS}/{flow_id}/runs", page_size=100)
    assert response.status_code == 200, response.text
    data: list[dict[str, Any]] = response.json()["data"]
    return data


async def _audits(world: FlowWorld, action: str, resource_id: str) -> list[AuditLog]:
    async with world.factory() as session:
        return list(
            await session.scalars(
                select(AuditLog)
                .where(AuditLog.action == action, AuditLog.resource_id == resource_id)
                .order_by(AuditLog.created_at)
            )
        )


async def test_report_requires_valid_signature(world: FlowWorld) -> None:
    flow = await world.active_flow()
    body = {"flow_id": flow["id"], "status": "running", "n8n_execution_id": "1"}
    assert (await send_report(world.client, body, signature="")).status_code == 401
    wrong = await send_report(world.client, body, secret="x" * 40)
    assert wrong.status_code == 401
    assert wrong.json()["error"]["code"] == "UNAUTHORIZED"
    stale = await send_report(world.client, body, timestamp=str(int(time.time()) - 3600))
    assert stale.status_code == 401
    assert await _runs(world, flow["id"]) == []

    world.app.state.settings.n8n_webhook_secret = None
    response = await send_report(world.client, body)
    assert response.status_code == 503


async def test_report_unknown_flow_or_event_is_404(world: FlowWorld) -> None:
    flow = await world.active_flow()
    other = await world.active_flow()
    response = await send_report(world.client, {"flow_id": str(uuid.uuid4()), "status": "running"})
    assert response.status_code == 404
    response = await send_report(
        world.client,
        {"flow_id": flow["id"], "event_id": str(uuid.uuid4()), "status": "running"},
    )
    assert response.status_code == 404
    other_event = await world.emit_copy(other["id"])
    response = await send_report(
        world.client, {"flow_id": flow["id"], "event_id": str(other_event), "status": "running"}
    )
    assert response.status_code == 404
    response = await send_report(world.client, {"flow_id": flow["id"], "status": "exploded"})
    assert response.status_code == 422


async def test_report_upserts_by_execution_id(world: FlowWorld) -> None:
    flow = await world.active_flow()
    event_id = await world.emit_copy(flow["id"])
    base = {"flow_id": flow["id"], "event_id": str(event_id), "n8n_execution_id": "exec-1"}
    first = await send_report(world.client, {**base, "status": "running"})
    assert first.status_code == 200, first.text
    run_id = first.json()["data"]["run_id"]
    assert first.json()["data"]["status"] == "running"

    done = await send_report(world.client, {**base, "status": "succeeded"})
    assert done.json()["data"] == {"run_id": run_id, "status": "succeeded"}
    # 晚到的 running 不會把終態蓋回去
    late = await send_report(world.client, {**base, "status": "running"})
    assert late.json()["data"] == {"run_id": run_id, "status": "succeeded"}

    [run] = await _runs(world, flow["id"])
    assert run["id"] == run_id and run["status"] == "succeeded"
    assert run["flow_version"] == 1 and run["event_id"] == str(event_id)
    assert run["event_type"] == events.SPECIFICATION_CONFIRMED
    assert run["started_at"] is not None and run["finished_at"] is not None
    assert await _audits(world, "automation.run.failed", flow["id"]) == []


async def test_failed_report_writes_audit(world: FlowWorld) -> None:
    flow = await world.active_flow()
    long_error = "寄信失敗：" + "x" * 3000
    response = await send_report(
        world.client,
        {
            "flow_id": flow["id"],
            "n8n_execution_id": "exec-f",
            "status": "failed",
            "error": long_error,
        },
    )
    assert response.status_code == 200, response.text
    [run] = await _runs(world, flow["id"])
    assert run["status"] == "failed" and len(run["error"]) == 2000
    assert run["event_id"] is None and run["event_type"] is None
    [audit] = await _audits(world, "automation.run.failed", flow["id"])
    assert audit.user_id is None
    assert audit.details["run_id"] == run["id"]
    assert audit.details["n8n_execution_id"] == "exec-f"
    assert len(audit.details["error"]) == 500
    # 重送同一個 failed 回報不重複寫稽核
    await send_report(
        world.client, {"flow_id": flow["id"], "n8n_execution_id": "exec-f", "status": "failed"}
    )
    assert len(await _audits(world, "automation.run.failed", flow["id"])) == 1

    filtered = await world.owner.get(f"{FLOWS}/{flow['id']}/runs", status="succeeded")
    assert filtered.json()["data"] == []


async def test_rerun_emits_new_copy_and_queued_run(world: FlowWorld) -> None:
    flow = await world.active_flow()
    failed = await world.failed_run(flow["id"])
    response = await world.owner.post(rerun_url(failed["run_id"]), {})
    assert response.status_code == 201, response.text
    new_run = response.json()["data"]
    assert new_run["status"] == "queued" and new_run["rerun_of"] == failed["run_id"]
    assert new_run["flow_version"] == 1
    assert new_run["event_id"] != failed["event_id"]
    assert new_run["event_type"] == events.SPECIFICATION_CONFIRMED

    async with world.factory() as session:
        original = await session.get(EventOutbox, uuid.UUID(failed["event_id"]))
        event = await session.get(EventOutbox, uuid.UUID(new_run["event_id"]))
    assert original is not None and event is not None
    assert event.status == "pending" and str(event.target_flow_id) == flow["id"]
    assert event.payload["rerun_of_event_id"] == failed["event_id"]
    assert event.payload["flow_id"] == flow["id"]
    assert event.payload["specification"] == original.payload["specification"]
    assert event.occurred_at == original.occurred_at
    assert event.actor_user_id == original.actor_user_id

    [audit] = await _audits(world, "automation.run.rerun", flow["id"])
    assert audit.user_id == world.owner.id
    assert audit.details["new_run_id"] == new_run["id"]
    assert audit.details["event_id"] == new_run["event_id"]

    # n8n 執行重跑的事件後回報：補上 execution id，更新同一筆 queued
    response = await send_report(
        world.client,
        {
            "flow_id": flow["id"],
            "event_id": new_run["event_id"],
            "n8n_execution_id": "exec-rerun",
            "status": "succeeded",
        },
    )
    assert response.json()["data"] == {"run_id": new_run["id"], "status": "succeeded"}
    runs = {run["id"]: run for run in await _runs(world, flow["id"])}
    assert len(runs) == 2
    assert runs[new_run["id"]]["n8n_execution_id"] == "exec-rerun"


async def test_rerun_schedule_flow_when_event_is_gone(world: FlowWorld) -> None:
    flow = await world.active_flow(trigger_event_type=events.SCHEDULE_TICK, cron="0 9 * * *")
    failed = await world.failed_run(flow["id"])
    async with world.factory() as session:
        await session.execute(
            delete(EventOutbox).where(EventOutbox.id == uuid.UUID(failed["event_id"]))
        )
        await session.commit()
    response = await world.admin.post(rerun_url(failed["run_id"]), {})
    assert response.status_code == 201, response.text
    async with world.factory() as session:
        event = await session.get(EventOutbox, uuid.UUID(response.json()["data"]["event_id"]))
    assert event is not None and event.event_type == events.SCHEDULE_TICK
    assert event.payload["rerun_of_run_id"] == failed["run_id"]
    assert event.payload["flow_id"] == flow["id"] and event.payload["scheduled_for"]

    other = await world.active_flow()
    gone = await world.failed_run(other["id"])
    async with world.factory() as session:
        await session.execute(
            delete(EventOutbox).where(EventOutbox.id == uuid.UUID(gone["event_id"]))
        )
        await session.commit()
    response = await world.admin.post(rerun_url(gone["run_id"]), {})
    assert response.status_code == 409
    assert response.json()["error"]["message"] == "原事件已不存在，無法重跑"


async def test_rerun_conflicts(world: FlowWorld) -> None:
    flow = await world.active_flow()
    event_id = await world.emit_copy(flow["id"])
    ok = await send_report(
        world.client,
        {
            "flow_id": flow["id"],
            "event_id": str(event_id),
            "n8n_execution_id": "e",
            "status": "succeeded",
        },
    )
    response = await world.admin.post(rerun_url(ok.json()["data"]["run_id"]), {})
    assert response.status_code == 409
    assert response.json()["error"]["message"] == "只有失敗的執行可以重跑"

    failed = await world.failed_run(flow["id"])
    assert (await world.admin.post(f"{FLOWS}/{flow['id']}/deactivate", {})).status_code == 200
    response = await world.admin.post(rerun_url(failed["run_id"]), {})
    assert response.status_code == 409
    assert response.json()["error"]["message"] == "流程未啟用，請先啟用再重跑"
    assert (await world.admin.post(rerun_url(str(uuid.uuid4())), {})).status_code == 404

    async with world.factory() as session:
        count = len(
            list(
                await session.scalars(
                    select(AutomationFlowRun).where(
                        AutomationFlowRun.flow_id == uuid.UUID(flow["id"])
                    )
                )
            )
        )
    assert count == 2
