"""A12 Maintenance Agent（#57）：診斷任務、白名單動作、上限與總開關、權限矩陣（假 Provider 腳本）。

- 診斷 → 白名單動作 → 驗證通過 → resolved（經 ops-worker 掃描自動排診斷的端到端）
- 驗證失敗 → waiting_human 並通知；需要看資料 → waiting_human 且沒有任何動作
- Token 預算用完、逾時、取消 → 診斷未完成並轉 waiting_human
- 總開關關閉只診斷不動手（人工按仍可執行）；同目標一小時內超過上限 → 拒絕並 waiting_human
- A12 停用：異常照常建立、沒有診斷任務；非白名單代碼 400 且不留紀錄
- 權限矩陣與維運設定
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.permissions import AUDITOR, GENERAL_USER, IT_ADMIN
from app.models import (
    AgentExecution,
    AgentTask,
    Attachment,
    AuditLog,
    EventOutbox,
    Incident,
    LlmCall,
    RemediationAction,
)
from app.services import incidents as svc
from app.services.remediation.actions.rerun_task import RerunTask
from app.services.remediation.base import VerificationResult
from jb_one_llm.testing import FakeProvider, FakeStep
from jb_one_worker.maintenance.runner import run_diagnosis
from jb_one_worker.ops_monitor.monitor import schedule_diagnoses
from jb_one_worker.ops_monitor.tasks import scan_incidents
from jb_one_worker.runtime import open_resources
from tests.conftest import ClientFactory, create_user
from tests.incident_helpers import (
    INCIDENTS,
    alert,
    events_of,
    incidents_by_target,
    notifications_of,
    ops_configure,
    post_alerts,
    reset_ops,
    unique_target,
)
from tests.maintenance_helpers import (
    ACTIONS,
    DIAGNOSE,
    SETTINGS,
    Enqueued,
    diagnosis_step,
    maintenance_env,
    needs_data_step,
    query_step,
    reset_maintenance,
    set_a12,
    unique_queue,
)
from tests.project_helpers import Actor, make_project, sign_in
from tests.task_helpers import capture_app
from tests.task_seed import ExecutionSpec, seed_task

pytestmark = pytest.mark.integration

TASKS = "/api/v1/ai/tasks"


@pytest.fixture
async def db(migrated_database: str) -> AsyncIterator[str]:
    await reset_ops(migrated_database)
    await reset_maintenance(migrated_database)
    yield migrated_database
    await reset_ops(migrated_database)
    await reset_maintenance(migrated_database)


async def _scalars(database_url: str, stmt: Any) -> list[Any]:
    engine = create_async_engine(database_url)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            return list(await session.scalars(stmt))
    finally:
        await engine.dispose()


async def _execute(database_url: str, *statements: Any) -> None:
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            for stmt in statements:
                await conn.execute(stmt)
    finally:
        await engine.dispose()


async def _incident(database_url: str, incident_id: uuid.UUID) -> Incident:
    [row] = await _scalars(database_url, select(Incident).where(Incident.id == incident_id))
    return row  # type: ignore[no-any-return]


async def _stuck_task(db: str, actor: Actor) -> uuid.UUID:
    """一個卡住的 AI 生成任務：需求分析這次執行已跑 11 分鐘（父任務逾時 600 秒）。"""
    project = await make_project(actor, "維運診斷測試專案")
    seeded = await seed_task(
        db,
        project_id=uuid.UUID(project["id"]),
        created_by=actor.id,
        status="running",
        executions=[ExecutionSpec(status="running")],
    )
    await _execute(
        db,
        update(AgentExecution)
        .where(AgentExecution.task_id == seeded.requirement_id)
        .values(started_at=datetime.now(UTC) - timedelta(minutes=11)),
    )
    return seeded.parent_id


async def _internal_incident(db: str, rule_code: str, target: str, **extra: Any) -> uuid.UUID:
    engine = create_async_engine(db)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            outcome = await svc.report_incident(
                session,
                svc.IncidentSignal(rule_code=rule_code, target=target, service="worker", **extra),
            )
            await session.commit()
            assert outcome.incident is not None
            return outcome.incident.id
    finally:
        await engine.dispose()


def _kinds(events: list[Any]) -> list[str]:
    return [e.payload["kind"] for e in events]


def _changes(events: list[Any]) -> list[tuple[str, str]]:
    return [
        (e.payload["from"], e.payload["to"]) for e in events if e.payload["kind"] == "status_change"
    ]


async def _put(actor: Actor, path: str, body: dict[str, Any]) -> Any:
    return await actor.client.put(path, headers=actor.headers, json=body)


# ---- 診斷 → 白名單動作 → 驗證通過 → resolved ----


async def test_auto_diagnosis_rerun_task_verified_and_resolved(
    db: str, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> None:
    await set_a12(db, status="enabled")
    admin = await create_user(db, roles=(IT_ADMIN,))
    owner = await create_user(db, roles=(GENERAL_USER,))
    fake = FakeProvider(
        [query_step("query_logs", {"service": "worker", "contains": "timeout"}), diagnosis_step()]
    )
    async with make_auth_client(configure=ops_configure(), attachment_root=str(tmp_path)) as client:
        owner_actor = await sign_in(client, owner)
        parent_id = await _stuck_task(db, owner_actor)
        # 掃描建立的 task_stuck 異常（high；共用測試庫裡別的測試留下的卡住任務不在這裡建立）
        await _internal_incident(
            db,
            "task_stuck",
            str(parent_id),
            details={"task_id": str(parent_id), "agent_code": "A02"},
            task_id=parent_id,
        )
        with maintenance_env(
            fake, database_url=db, redis_url=redis_url, attachment_root=tmp_path
        ) as enqueued:
            # ops-worker 掃描的最後一步：A12 啟用 → 自動排診斷並執行（eager）
            async with open_resources() as resources:
                assert await schedule_diagnoses(resources) == 1
        [incident] = await incidents_by_target(db, str(parent_id))
        actor = await sign_in(client, admin)

        # 異常：resolved，診斷報告與執行結果
        assert incident.status == "resolved"
        report = incident.diagnosis
        assert report is not None and report["status"] == "completed"
        assert report["decision"] == "remediate"
        assert report["auto_remediation"] == "executed"
        assert report["diagnosis"]["category"] == "platform"
        assert report["task_id"] == str(incident.diagnosis_task_id)
        [executed] = report["executed_actions"]
        assert executed["action_code"] == "rerun_task"
        assert executed["target"] == str(parent_id)
        assert executed["status"] == "succeeded"
        assert executed["triggered_by"] == "agent"

        # 時間軸：診斷→動作前驗證→執行→動作後驗證→關閉
        events = await events_of(db, incident.id)
        kinds = _kinds(events)
        for kind in (
            "diagnosis_requested",
            "diagnosis_completed",
            "precheck_passed",
            "action_started",
            "action_executed",
            "verification_passed",
        ):
            assert kind in kinds
        assert kinds.index("precheck_passed") < kinds.index("action_executed")
        assert kinds.index("action_executed") < kinds.index("verification_passed")
        assert _changes(events) == [
            ("open", "diagnosing"),
            ("diagnosing", "auto_fixing"),
            ("auto_fixing", "resolved"),
        ]
        diagnosis_task_id = incident.diagnosis_task_id
        assert all(
            e.task_id == diagnosis_task_id
            for e in events
            if e.payload["kind"].startswith(("diagnosis", "action", "precheck", "verification"))
        )

        # 任務：Phase 2 任務機制（沒有專案、input 連回異常、執行紀錄有 Token）
        [task] = await _scalars(db, select(AgentTask).where(AgentTask.id == diagnosis_task_id))
        assert task.task_type == "diagnose" and task.agent_code == "A12"
        assert task.project_id is None and task.conversation_id is None
        assert task.status == "succeeded"
        assert task.input["incident_id"] == str(incident.id)
        assert task.result["decision"] == "remediate"
        assert task.result["executed_action"]["status"] == "succeeded"
        [execution] = await _scalars(
            db, select(AgentExecution).where(AgentExecution.task_id == task.id)
        )
        assert execution.status == "succeeded"
        assert execution.token_input == 1500 and execution.token_output == 380
        calls = await _scalars(db, select(LlmCall).where(LlmCall.task_id == task.id))
        assert len(calls) == 2 and {c.agent_code for c in calls} == {"A12"}
        # 模型拿到的工具：四個唯讀查詢＋submit_diagnosis（沒有資料庫查詢工具）
        assert [t.name for t in fake.requests[0].tools] == [
            "query_logs",
            "query_metrics",
            "query_task_records",
            "query_deployments",
            "submit_diagnosis",
        ]

        # 白名單動作：重跑卡住的任務（#29 的 prepare_retry）並交給 Celery，寫稽核
        [rerun] = await _scalars(db, select(AgentTask).where(AgentTask.id == parent_id))
        assert rerun.status == "queued" and rerun.retry_count == 1
        assert enqueued.agent_tasks == [parent_id]
        # 停掉卡住的那次執行時父任務轉過 failed，outbox 要有 agent_task.failed（#69、#134）
        events_out = await _scalars(
            db, select(EventOutbox).where(EventOutbox.event_type == "agent_task.failed")
        )
        [failed] = [e for e in events_out if e.payload["task"]["id"] == str(parent_id)]
        assert failed.actor_user_id == owner.id
        assert failed.project_id == rerun.project_id
        assert failed.payload["task"]["status"] == "failed"
        assert failed.payload["task"]["retry_count"] == 0
        assert failed.payload["error"] == {
            "code": "timeout",
            "stage": None,
            "detail_code": "AI_TASK_STUCK",
        }
        [action] = await _scalars(
            db, select(RemediationAction).where(RemediationAction.incident_id == incident.id)
        )
        assert action.status == "succeeded" and action.triggered_by == "agent"
        assert action.task_id == diagnosis_task_id
        assert action.precheck and action.precheck["ok"] is True
        assert action.verification and action.verification["passed"] is True
        [audit] = await _scalars(db, select(AuditLog).where(AuditLog.id == action.audit_log_id))
        assert audit.action == "ops.remediation.succeeded"
        assert audit.user_id is None
        assert audit.details["target"] == str(parent_id)
        assert audit.details["precheck"]["ok"] is True
        assert audit.details["verification"]["passed"] is True

        # 任務管理：可篩 A12，連回異常；明細與日誌看得到
        listed = await actor.get(TASKS, agent_code="A12")
        assert listed.status_code == 200, listed.text
        [item] = [t for t in listed.json()["data"] if t["id"] == str(task.id)]
        assert item["incident_id"] == str(incident.id)
        assert item["project_id"] is None and item["project_name"] is None
        assert item["task_type"] == "diagnose"
        assert (await actor.get(f"{TASKS}/{task.id}")).status_code == 200
        logs = await actor.get(f"{TASKS}/{task.id}/logs")
        assert logs.status_code == 200 and logs.json()["data"][0]["agent_code"] == "A12"
        overview = await actor.get(f"{TASKS}/{task.id}/overview")
        assert overview.json()["data"]["incident_id"] == str(incident.id)
        # 一般使用者看不到沒有專案的診斷任務
        outsider = await sign_in(client, owner)
        assert (await outsider.get(f"{TASKS}/{task.id}")).status_code == 404

        # 詳情 API：診斷、任務、A12 狀態
        detail = (await actor.get(f"{INCIDENTS}/{incident.id}")).json()["data"]
        assert detail["diagnosis_task_id"] == str(task.id)
        assert detail["maintenance"] == {"agent_enabled": True, "auto_remediation_enabled": True}
        history = (await actor.get(ACTIONS.format(id=incident.id))).json()["data"]
        assert [h["status"] for h in history] == ["succeeded"]
        assert history[0]["action_name"] == "重跑卡住或逾時的任務"


async def test_verification_failure_escalates_and_notifies(
    db: str,
    redis_url: str,
    make_auth_client: ClientFactory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def failing_verify(self: RerunTask, ctx: Any) -> VerificationResult:
        return VerificationResult(False, "任務沒有回到佇列（測試）", {"status": "failed"})

    monkeypatch.setattr(RerunTask, "verify", failing_verify)
    await set_a12(db, status="enabled")
    admin = await create_user(db, roles=(IT_ADMIN,))
    async with make_auth_client(configure=ops_configure(), attachment_root=str(tmp_path)) as client:
        actor = await sign_in(client, admin)
        parent_id = await _stuck_task(db, actor)
        incident_id = await _internal_incident(
            db, "task_stuck", str(parent_id), details={"task_id": str(parent_id)}
        )
        with maintenance_env(
            FakeProvider([diagnosis_step()]),
            database_url=db,
            redis_url=redis_url,
            attachment_root=tmp_path,
        ):
            response = await actor.post(DIAGNOSE.format(id=incident_id), {"note": "請看一下"})
        assert response.status_code == 202, response.text
    incident = await _incident(db, incident_id)
    assert incident.status == "waiting_human"
    [action] = await _scalars(
        db, select(RemediationAction).where(RemediationAction.incident_id == incident_id)
    )
    assert action.status == "verification_failed"
    events = await events_of(db, incident_id)
    assert "verification_failed" in _kinds(events)
    assert _changes(events)[-1] == ("auto_fixing", "waiting_human")
    notified = [e for e in events if e.payload["kind"] == "notified"]
    assert notified and "驗證沒通過" in notified[-1].payload["reason"]
    titles = [n.title for n in await notifications_of(db, admin.id)]
    assert any(t.startswith("［待人工處置］") for t in titles)
    assert incident.diagnosis and incident.diagnosis["executed_actions"][0]["status"] == (
        "verification_failed"
    )


async def test_needs_data_goes_to_human_without_any_action(
    db: str, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> None:
    await set_a12(db, status="enabled")
    admin = await create_user(db, roles=(IT_ADMIN,))
    target = unique_target("data")
    fake = FakeProvider([needs_data_step()])
    async with make_auth_client(configure=ops_configure(), attachment_root=str(tmp_path)) as client:
        with maintenance_env(fake, database_url=db, redis_url=redis_url, attachment_root=tmp_path):
            # webhook 建立 medium 以上的異常 → 立刻自動排診斷（eager 在同一個請求裡跑完）
            response = await post_alerts(client, alert("api_5xx_ratio", target=target))
            assert response.status_code == 200
        [incident] = await incidents_by_target(db, target)
        assert incident.status == "waiting_human"
        assert incident.diagnosis is not None
        assert incident.diagnosis["decision"] == "needs_data"
        assert incident.diagnosis["auto_remediation"] == "not_applicable"
        assert incident.diagnosis["needs_data_reason"].startswith("懷疑")
        assert (
            await _scalars(
                db, select(RemediationAction).where(RemediationAction.incident_id == incident.id)
            )
            == []
        )
        events = await events_of(db, incident.id)
        assert not any(e.type == "action" for e in events)
        assert _changes(events) == [("open", "diagnosing"), ("diagnosing", "waiting_human")]
        reason = [e for e in events if e.payload["kind"] == "notified"][-1].payload["reason"]
        assert "需要看實際資料" in reason
        actor = await sign_in(client, admin)
        detail = (await actor.get(f"{INCIDENTS}/{incident.id}")).json()["data"]
        assert detail["diagnosis"]["decision"] == "needs_data"


async def test_budget_exhausted_marks_diagnosis_incomplete(
    db: str, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> None:
    await set_a12(db, status="enabled", token_budget=500)
    admin = await create_user(db, roles=(IT_ADMIN,))
    fake = FakeProvider([query_step("query_logs", {"service": "worker"}), diagnosis_step()])
    target = unique_target("budget")
    incident_id = await _internal_incident(db, "queue_backlog", target)
    async with make_auth_client(configure=ops_configure(), attachment_root=str(tmp_path)) as client:
        actor = await sign_in(client, admin)
        with maintenance_env(fake, database_url=db, redis_url=redis_url, attachment_root=tmp_path):
            assert (await actor.post(DIAGNOSE.format(id=incident_id), {})).status_code == 202
    incident = await _incident(db, incident_id)
    assert incident.status == "waiting_human"
    assert incident.diagnosis is not None and incident.diagnosis["status"] == "incomplete"
    assert "Token 預算用完" in incident.diagnosis["incomplete_reason"]
    [task] = await _scalars(db, select(AgentTask).where(AgentTask.id == incident.diagnosis_task_id))
    assert task.status == "failed" and task.error["code"] == "budget_exceeded"
    assert "diagnosis_incomplete" in _kinds(await events_of(db, incident_id))
    assert fake.calls == 1  # 預算用完後不再呼叫模型
    assert (
        await _scalars(
            db, select(RemediationAction).where(RemediationAction.incident_id == incident_id)
        )
        == []
    )


async def test_timeout_marks_diagnosis_incomplete(
    db: str, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> None:
    await set_a12(db, status="enabled", timeout_seconds=1)
    admin = await create_user(db, roles=(IT_ADMIN,))
    slow = FakeStep.reply("", delay_seconds=3)
    incident_id = await _internal_incident(db, "queue_backlog", unique_target("slow"))
    async with make_auth_client(configure=ops_configure(), attachment_root=str(tmp_path)) as client:
        actor = await sign_in(client, admin)
        with maintenance_env(
            FakeProvider([slow]), database_url=db, redis_url=redis_url, attachment_root=tmp_path
        ):
            assert (await actor.post(DIAGNOSE.format(id=incident_id), {})).status_code == 202
    incident = await _incident(db, incident_id)
    assert incident.status == "waiting_human"
    assert incident.diagnosis is not None and incident.diagnosis["status"] == "incomplete"
    assert "逾時" in incident.diagnosis["incomplete_reason"]
    [task] = await _scalars(db, select(AgentTask).where(AgentTask.id == incident.diagnosis_task_id))
    assert task.status == "failed" and task.error["code"] == "timeout"


async def test_cancelled_diagnosis_goes_to_human(
    db: str, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> None:
    await set_a12(db, status="enabled")
    admin = await create_user(db, roles=(IT_ADMIN,))
    general = await create_user(db, roles=(GENERAL_USER,))
    incident_id = await _internal_incident(db, "queue_backlog", unique_target("cancel"))
    queued: list[uuid.UUID] = []
    apps: list[FastAPI] = []

    def hooks(app: FastAPI) -> None:
        ops_configure()(app)
        app.state.enqueue_diagnosis = queued.append

    async with make_auth_client(configure=capture_app(apps, hooks)) as client:
        actor = await sign_in(client, admin)
        response = await actor.post(DIAGNOSE.format(id=incident_id), {"note": "補充：剛換過設定"})
        assert response.status_code == 202, response.text
        task_id = uuid.UUID(response.json()["data"]["task_id"])
        assert queued == [task_id]
        assert response.json()["data"]["incident"]["status"] == "diagnosing"
        # 已有進行中的診斷 → 409
        assert (await actor.post(DIAGNOSE.format(id=incident_id), {})).status_code == 409
        # 診斷任務不屬於專案：一般使用者 404；管理者取消只設 cancel_requested
        other = await sign_in(client, general)
        assert (await other.post(f"{TASKS}/{task_id}/cancel", {})).status_code == 404
        cancel = await actor.post(f"{TASKS}/{task_id}/cancel", {})
        assert cancel.status_code == 202, cancel.text
        assert cancel.json()["data"]["cancel_requested"] is True
        assert (await actor.post(f"{TASKS}/{task_id}/retry", {})).status_code == 409
        assert (await actor.post(f"{TASKS}/{task_id}/handover", {})).status_code == 409
    [task] = await _scalars(db, select(AgentTask).where(AgentTask.id == task_id))
    assert task.input["note"] == "補充：剛換過設定" and task.input["trigger"] == "user"
    fake = FakeProvider([diagnosis_step()])
    with maintenance_env(fake, database_url=db, redis_url=redis_url, attachment_root=tmp_path):
        assert await run_diagnosis(task_id) == "cancelled"
    assert fake.calls == 0
    incident = await _incident(db, incident_id)
    assert incident.status == "waiting_human"
    assert incident.diagnosis and incident.diagnosis["incomplete_reason"] == "診斷已取消"
    audits = await _scalars(db, select(AuditLog).where(AuditLog.action == "ops.incident.diagnose"))
    assert any(a.resource_id == str(incident_id) for a in audits)


# ---- 總開關、上限、A12 停用、白名單 ----


async def test_master_switch_off_only_diagnoses_and_manual_still_works(
    db: str, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> None:
    await set_a12(db, status="enabled")
    admin = await create_user(db, roles=(IT_ADMIN,))
    recorder = Enqueued()

    def hooks(app: FastAPI) -> None:
        ops_configure()(app)
        app.state.enqueue_agent_task = recorder  # 人工按的重跑：排入 Celery 換成記錄器

    async with make_auth_client(configure=hooks, attachment_root=str(tmp_path)) as client:
        actor = await sign_in(client, admin)
        paused = await _put(actor, SETTINGS, {"auto_remediation_enabled": False})
        assert paused.status_code == 200, paused.text
        assert paused.json()["data"]["auto_remediation_enabled"] is False
        parent_id = await _stuck_task(db, actor)
        incident_id = await _internal_incident(
            db, "task_stuck", str(parent_id), details={"task_id": str(parent_id)}
        )
        with maintenance_env(
            FakeProvider([diagnosis_step()]),
            database_url=db,
            redis_url=redis_url,
            attachment_root=tmp_path,
            enqueue=recorder,
        ) as enqueued:
            assert (await actor.post(DIAGNOSE.format(id=incident_id), {})).status_code == 202
            incident = await _incident(db, incident_id)
            assert incident.status == "waiting_human"
            assert incident.diagnosis and incident.diagnosis["auto_remediation"] == "paused"
            assert (
                await _scalars(
                    db,
                    select(RemediationAction).where(RemediationAction.incident_id == incident_id),
                )
                == []
            )
            assert enqueued.agent_tasks == []
            # 人工按「執行建議的修復」不受總開關影響（同一條路徑）
            manual = await actor.post(
                ACTIONS.format(id=incident_id), {"action_code": "rerun_task", "note": "人工確認"}
            )
        assert manual.status_code == 200, manual.text
        data = manual.json()["data"]
        assert data["action"]["status"] == "succeeded"
        assert data["action"]["triggered_by"] == "user"
        assert data["action"]["target"] == str(parent_id)
        assert data["incident"]["status"] == "resolved"
        assert enqueued.agent_tasks == [parent_id]
        [audit] = await _scalars(
            db, select(AuditLog).where(AuditLog.id == uuid.UUID(data["action"]["audit_log_id"]))
        )
        assert audit.user_id == admin.id and audit.details["reason"] == "人工確認"


async def _push_expired(redis_url: str, queue: str, count: int = 2) -> None:
    client: Redis = Redis.from_url(redis_url, decode_responses=True)
    expired = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    try:
        for index in range(count):
            await client.lpush(
                queue,
                json.dumps({"headers": {"id": f"x{index}", "task": "t", "expires": expired}}),
            )
        await client.lpush(queue, json.dumps({"headers": {"id": "keep", "task": "t"}}))
    finally:
        await client.aclose()


async def _queue_items(redis_url: str, queue: str) -> list[str]:
    client: Redis = Redis.from_url(redis_url, decode_responses=True)
    try:
        return [str(item) for item in await client.lrange(queue, 0, -1)]
    finally:
        await client.delete(queue)
        await client.aclose()


async def test_purge_queue_and_hourly_limit_refuses_then_escalates(
    db: str, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> None:
    admin = await create_user(db, roles=(IT_ADMIN,))
    queue = unique_queue()

    def hooks(app: FastAPI) -> None:
        ops_configure()(app)
        app.state.ops_config = app.state.ops_config.model_copy(
            update={"ops_remediation_queues": queue}
        )

    async with make_auth_client(configure=hooks, attachment_root=str(tmp_path)) as client:
        actor = await sign_in(client, admin)
        limit = await _put(actor, SETTINGS, {"hourly_limit_default": 1})
        assert limit.status_code == 200
        with maintenance_env(
            FakeProvider(),
            database_url=db,
            redis_url=redis_url,
            attachment_root=tmp_path,
            queues=(queue,),
        ):
            await post_alerts(client, alert("queue_backlog", target=queue))
            [first] = await incidents_by_target(db, queue)
            await actor.post(f"{INCIDENTS}/{first.id}/acknowledge", {})
            await _push_expired(redis_url, queue)
            purge = await actor.post(
                ACTIONS.format(id=first.id), {"action_code": "purge_expired_queue"}
            )
            assert purge.status_code == 200, purge.text
            assert purge.json()["data"]["action"]["status"] == "succeeded"
            assert purge.json()["data"]["action"]["result"]["details"]["removed"] == 2
            assert purge.json()["data"]["incident"]["status"] == "resolved"
            # 同一個佇列再觸發 → 新的一筆；一小時內已修復 1 次（上限 1）→ 拒絕並轉人工
            await post_alerts(
                client,
                alert("queue_backlog", target=queue, starts_at=datetime.now(UTC)),
            )
            second = next(i for i in await incidents_by_target(db, queue) if i.id != first.id)
            await actor.post(f"{INCIDENTS}/{second.id}/acknowledge", {})
            await _push_expired(redis_url, queue)
            refused = await actor.post(
                ACTIONS.format(id=second.id), {"action_code": "purge_expired_queue"}
            )
        assert refused.status_code == 200, refused.text
        data = refused.json()["data"]
        assert data["action"]["status"] == "refused"
        assert data["incident"]["status"] == "waiting_human"
        assert "上限" in data["action"]["precheck"]["summary"]
        remaining = await _queue_items(redis_url, queue)
        assert len(remaining) == 4  # 第二次沒有執行：舊的保留訊息＋新推的 2 筆過期＋1 筆保留
        events = await events_of(db, second.id)
        assert "action_refused" in _kinds(events)
        assert any(e.payload["kind"] == "notified" for e in events)
        [refused_row] = await _scalars(
            db, select(RemediationAction).where(RemediationAction.incident_id == second.id)
        )
        [audit] = await _scalars(
            db, select(AuditLog).where(AuditLog.id == refused_row.audit_log_id)
        )
        assert audit.action == "ops.remediation.refused"


async def test_agent_refused_when_limit_reached(
    db: str, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> None:
    """Agent 自動執行也受每小時上限：同目標已達上限 → refused、waiting_human。"""
    await set_a12(db, status="enabled")
    admin = await create_user(db, roles=(IT_ADMIN,))
    async with make_auth_client(configure=ops_configure(), attachment_root=str(tmp_path)) as client:
        actor = await sign_in(client, admin)
        await _put(actor, SETTINGS, {"actions": {"rerun_task": {"hourly_limit": 1}}})
        parent_id = await _stuck_task(db, actor)
        incident_id = await _internal_incident(
            db, "task_stuck", str(parent_id), details={"task_id": str(parent_id)}
        )
        engine = create_async_engine(db)
        try:
            async with AsyncSession(engine) as session:
                session.add(
                    RemediationAction(
                        incident_id=incident_id,
                        action_code="purge_expired_queue",
                        target=str(parent_id),
                        status="succeeded",
                        triggered_by="user",
                    )
                )
                await session.commit()
        finally:
            await engine.dispose()
        with maintenance_env(
            FakeProvider([diagnosis_step()]),
            database_url=db,
            redis_url=redis_url,
            attachment_root=tmp_path,
        ) as enqueued:
            assert (await actor.post(DIAGNOSE.format(id=incident_id), {})).status_code == 202
    incident = await _incident(db, incident_id)
    assert incident.status == "waiting_human"
    rows = await _scalars(
        db,
        select(RemediationAction)
        .where(RemediationAction.incident_id == incident_id)
        .order_by(RemediationAction.started_at),
    )
    assert [r.status for r in rows] == ["succeeded", "refused"]
    assert rows[1].triggered_by == "agent"
    assert enqueued.agent_tasks == []
    [task] = await _scalars(db, select(AgentTask).where(AgentTask.id == parent_id))
    assert task.status == "running"  # 沒有被動到


async def test_disabled_agent_creates_incident_without_diagnosis(
    db: str, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> None:
    admin = await create_user(db, roles=(IT_ADMIN,))
    target = unique_target("off")
    fake = FakeProvider([diagnosis_step()])
    async with make_auth_client(configure=ops_configure()) as client:
        with maintenance_env(fake, database_url=db, redis_url=redis_url, attachment_root=tmp_path):
            assert (await post_alerts(client, alert(target=target))).status_code == 200
            assert scan_incidents.apply().get() >= 0
        [incident] = await incidents_by_target(db, target)
        assert incident.status == "open"
        assert incident.diagnosis_task_id is None and incident.diagnosis is None
        assert fake.calls == 0
        assert await _scalars(db, select(AgentTask).where(AgentTask.task_type == "diagnose")) == []
        actor = await sign_in(client, admin)
        detail = (await actor.get(f"{INCIDENTS}/{incident.id}")).json()["data"]
        assert detail["maintenance"]["agent_enabled"] is False
        conflict = await actor.post(DIAGNOSE.format(id=incident.id), {})
        assert conflict.status_code == 409
        assert "沒有啟用" in conflict.json()["error"]["message"]
        settings = (await actor.get(SETTINGS)).json()["data"]
        assert settings["maintenance_agent"] == {
            "code": "A12",
            "status": "disabled",
            "implemented": True,
        }


async def test_unknown_action_code_is_rejected_without_record(
    db: str, make_auth_client: ClientFactory
) -> None:
    admin = await create_user(db, roles=(IT_ADMIN,))
    target = unique_target("bad")
    async with make_auth_client(configure=ops_configure()) as client:
        await post_alerts(client, alert(target=target))
        [incident] = await incidents_by_target(db, target)
        actor = await sign_in(client, admin)
        for code in ("restart_database", "drop_table", "rerun_task; rm -rf /"):
            response = await actor.post(ACTIONS.format(id=incident.id), {"action_code": code})
            assert response.status_code == 400, response.text
            assert response.json()["error"]["code"] == "REMEDIATION_ACTION_UNKNOWN"
        # 已關閉的異常不能執行
        await actor.post(f"{INCIDENTS}/{incident.id}/false-positive", {})
        closed = await actor.post(ACTIONS.format(id=incident.id), {"action_code": "rerun_task"})
        assert closed.status_code == 409
        missing = await actor.post(ACTIONS.format(id=uuid.uuid4()), {"action_code": "rerun_task"})
        assert missing.status_code == 404
    assert (
        await _scalars(
            db, select(RemediationAction).where(RemediationAction.incident_id == incident.id)
        )
        == []
    )


async def test_release_temp_attachments_action(
    db: str, make_auth_client: ClientFactory, tmp_path: Path
) -> None:
    admin = await create_user(db, roles=(IT_ADMIN,))
    async with make_auth_client(configure=ops_configure(), attachment_root=str(tmp_path)) as client:
        actor = await sign_in(client, admin)
        project = await make_project(actor, "附件暫存測試")
        stale_file = tmp_path / "aa" / "bb" / uuid.uuid4().hex
        stale_file.parent.mkdir(parents=True)
        stale_file.write_bytes(b"temp")
        fresh_file = tmp_path / "aa" / "bb" / uuid.uuid4().hex
        fresh_file.write_bytes(b"fresh")
        engine = create_async_engine(db)
        try:
            async with AsyncSession(engine) as session:
                for path, age in ((stale_file, 30), (fresh_file, 1)):
                    session.add(
                        Attachment(
                            project_id=uuid.UUID(project["id"]),
                            filename="a.txt",
                            mime="text/plain",
                            size_bytes=4,
                            storage_path=str(path.relative_to(tmp_path)),
                            created_by=admin.id,
                            created_at=datetime.now(UTC) - timedelta(hours=age),
                        )
                    )
                await session.commit()
        finally:
            await engine.dispose()
        incident_id = await _internal_incident(db, "disk_usage", unique_target("disk"))
        await actor.post(f"{INCIDENTS}/{incident_id}/acknowledge", {})
        response = await actor.post(
            ACTIONS.format(id=incident_id), {"action_code": "release_temp_attachments"}
        )
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert data["action"]["target"] == "attachments"
        assert data["action"]["status"] == "succeeded", data["action"]
        assert data["action"]["result"]["details"]["attachments"] >= 1
        assert not stale_file.exists() and fresh_file.exists()
        # 沒有過期暫存檔了：再按一次前置檢查不通過，不執行
        again_id = await _internal_incident(db, "disk_usage", unique_target("disk"))
        await actor.post(f"{INCIDENTS}/{again_id}/acknowledge", {})
        again = await actor.post(
            ACTIONS.format(id=again_id), {"action_code": "release_temp_attachments"}
        )
        assert again.json()["data"]["action"]["status"] == "precheck_failed"
        assert fresh_file.exists()


# ---- 維運設定與權限矩陣 ----


async def test_settings_roundtrip_and_cannot_add_actions(
    db: str, make_auth_client: ClientFactory
) -> None:
    admin = await create_user(db, roles=(IT_ADMIN,))
    async with make_auth_client(configure=ops_configure()) as client:
        actor = await sign_in(client, admin)
        initial = (await actor.get(SETTINGS)).json()["data"]
        assert initial["auto_remediation_enabled"] is True
        assert initial["hourly_limit_default"] == 2
        assert [a["code"] for a in initial["actions"]] == [
            "rerun_task",
            "purge_expired_queue",
            "release_temp_attachments",
            "restart_code_service",  # P7-h #60
            "restore_test_environment",
        ]
        limits = {a["code"]: a["effective_hourly_limit"] for a in initial["actions"]}
        assert all(a["enabled"] for a in initial["actions"])
        assert limits == {
            "rerun_task": 2,
            "purge_expired_queue": 2,
            "release_temp_attachments": 2,
            "restart_code_service": 2,
            "restore_test_environment": 1,
        }
        updated = await _put(
            actor,
            SETTINGS,
            {
                "auto_remediation_enabled": False,
                "hourly_limit_default": 3,
                "actions": {"purge_expired_queue": {"enabled": False, "hourly_limit": 5}},
            },
        )
        assert updated.status_code == 200, updated.text
        data = updated.json()["data"]
        assert data["auto_remediation_enabled"] is False
        assert data["hourly_limit_default"] == 3
        purge = next(a for a in data["actions"] if a["code"] == "purge_expired_queue")
        assert purge["enabled"] is False and purge["effective_hourly_limit"] == 5
        rerun = next(a for a in data["actions"] if a["code"] == "rerun_task")
        assert rerun["effective_hourly_limit"] == 3 and rerun["hourly_limit"] is None
        assert data["updated_by"] == str(admin.id)
        # 白名單不能從 API 新增；格式錯誤 422
        added = await _put(actor, SETTINGS, {"actions": {"restart_container": {"enabled": True}}})
        assert added.status_code == 400
        assert added.json()["error"]["code"] == "REMEDIATION_ACTION_UNKNOWN"
        for body in ({}, {"hourly_limit_default": 0}, {"hourly_limit_default": 21}, {"x": 1}):
            assert (await _put(actor, SETTINGS, body)).status_code == 422
        # 停用的動作：人工按也會被拒絕
        target = unique_target("dis")
        await post_alerts(client, alert(target=target))
        [incident] = await incidents_by_target(db, target)
        await actor.post(f"{INCIDENTS}/{incident.id}/acknowledge", {})
        refused = await actor.post(
            ACTIONS.format(id=incident.id),
            {"action_code": "purge_expired_queue", "target": "agents"},
        )
        assert refused.json()["data"]["action"]["status"] == "refused"
        assert "停用" in refused.json()["data"]["action"]["precheck"]["summary"]
    audits = await _scalars(db, select(AuditLog).where(AuditLog.action == "ops.settings.updated"))
    mine = [a for a in audits if a.user_id == admin.id]
    assert mine and {c["field"] for c in mine[-1].details["changes"]} == {
        "auto_remediation_enabled",
        "hourly_limit_default",
        "actions.purge_expired_queue.enabled",
        "actions.purge_expired_queue.hourly_limit",
    }


async def test_permission_matrix(db: str, make_auth_client: ClientFactory) -> None:
    admin = await create_user(db, roles=(IT_ADMIN,))
    auditor = await create_user(db, roles=(AUDITOR,))
    general = await create_user(db, roles=(GENERAL_USER,))
    target = unique_target("perm")
    async with make_auth_client(configure=ops_configure()) as client:
        await post_alerts(client, alert(target=target))
        [incident] = await incidents_by_target(db, target)
        actors = {
            "admin": await sign_in(client, admin),
            "auditor": await sign_in(client, auditor),
            "general": await sign_in(client, general),
        }
        diagnose = DIAGNOSE.format(id=incident.id)
        actions = ACTIONS.format(id=incident.id)
        bad_action = {"action_code": "not_whitelisted"}
        expected: dict[str, dict[str, int]] = {
            # A12 停用：管理者 409，其他人在權限就被擋下
            "diagnose": {"admin": 409, "auditor": 403, "general": 403},
            "action": {"admin": 400, "auditor": 403, "general": 403},
            "list_actions": {"admin": 200, "auditor": 200, "general": 403},
            "get_settings": {"admin": 200, "auditor": 200, "general": 403},
            "put_settings": {"admin": 200, "auditor": 403, "general": 403},
        }
        for who, actor in actors.items():
            got = {
                "diagnose": (await actor.post(diagnose, {})).status_code,
                "action": (await actor.post(actions, bad_action)).status_code,
                "list_actions": (await actor.get(actions)).status_code,
                "get_settings": (await actor.get(SETTINGS)).status_code,
                "put_settings": (
                    await _put(actor, SETTINGS, {"hourly_limit_default": 2})
                ).status_code,
            }
            assert got == {key: expected[key][who] for key in expected}, who
        # 未登入一律 401
        assert (await client.post(diagnose, json={})).status_code == 401
        assert (await client.post(actions, json=bad_action)).status_code == 401
        assert (await client.get(SETTINGS)).status_code == 401
        assert (await client.put(SETTINGS, json={"hourly_limit_default": 2})).status_code == 401


async def test_settings_permission_seeded_for_it_admin(db: str) -> None:
    from app.models import Permission, Role, RolePermission

    rows = await _scalars(
        db,
        select(Role.code)
        .join(RolePermission, RolePermission.role_id == Role.id)
        .join(Permission, Permission.id == RolePermission.permission_id)
        .where(Permission.code == "ops.settings.manage"),
    )
    assert set(rows) == {"system_admin", "it_admin"}
