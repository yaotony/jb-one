"""執行一個 Maintenance Agent 診斷任務（#57）。

流程（Phase 2 的任務狀態機：`queued → running → succeeded | failed | cancelled`）：

1. 任務不是 queued（Celery 重送、已取消）就略過；已要求取消就直接轉 cancelled（不呼叫模型）。
2. 向 Redis 取執行名額（與 AI 生成任務共用 `AI_MAX_CONCURRENT_TASKS`）；沒有名額時任務留在
   queued，由 ops-worker 下次掃描（`requeue_stale_diagnoses`）重新排入。
3. 建 `agent_executions`，跑 A12 的 LangGraph 圖（逾時＝任務的 `timeout_seconds`）。
4. 成功 → succeeded；異常若仍在 diagnosing（沒有自動修復）就轉 waiting_human 並通知。
5. 逾時、Token 預算用完、取消、Agent 或 Gateway 錯誤 → 任務 failed／cancelled，異常寫
   「診斷未完成」並轉 waiting_human 並通知（`maintenance.mark_incomplete`）。
6. 失敗時也照 #48 的規則檢查 A12 是否連續失敗（建立的異常不會再自動診斷）。
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import structlog
from sqlalchemy import func, select

from app.core.logging import get_logger
from app.core.ops_config import OpsConfig, load_ops_config
from app.models import Agent, AgentExecution, AgentTask
from app.services import agent_tasks as tasks
from app.services import incidents as svc
from app.services import maintenance
from app.services.ops_clients import OpsClients, build_ops_clients
from app.services.remediation.base import RemediationDeps
from app.services.task_failures import (
    AGENT_ERROR,
    BUDGET_EXCEEDED,
    TIMEOUT,
    failure,
    reason_for_gateway_error,
)
from jb_one_agents import engine_version
from jb_one_agents.agents import DIAGNOSE_TASK_TYPE, MAINTENANCE_AGENT, AgentError
from jb_one_llm import BudgetExceededError, GatewayError
from jb_one_worker.agent_runtime import TaskCancelledError, log_entry
from jb_one_worker.concurrency import acquire_slot, release_and_dispatch
from jb_one_worker.maintenance import overrides
from jb_one_worker.maintenance.runtime import DbMaintenanceRuntime, DiagnosisSnapshot
from jb_one_worker.ops_monitor.monitor import after_stage_failure
from jb_one_worker.runtime import WorkerResources, open_resources

logger = get_logger(__name__)

CANCELLED_REASON = "診斷已取消"


async def run_diagnosis(task_id: uuid.UUID) -> str:
    async with open_resources() as resources:
        return await DiagnosisRunner(resources).run(task_id)


def remediation_deps(resources: WorkerResources, config: OpsConfig) -> RemediationDeps:
    enqueue = overrides.current.enqueue_agent_task
    if enqueue is None:
        from jb_one_worker.tasks import enqueue_agent_task

        enqueue = enqueue_agent_task
    restart = overrides.current.dispatch_service_restart
    if restart is None:
        from jb_one_worker.service_deploy_tasks import enqueue_service_restart

        restart = enqueue_service_restart
    deploy = overrides.current.enqueue_deployment
    if deploy is None:
        from jb_one_worker.deploy_tasks import enqueue_deployment

        deploy = enqueue_deployment
    deps = RemediationDeps(
        redis=resources.redis,
        attachment_root=Path(resources.settings.attachment_root),
        allowed_queues=config.remediation_queues,
        temp_attachment_max_age=timedelta(hours=config.ops_temp_attachment_max_age_hours),
        task_key_prefix=resources.settings.task_redis_key_prefix,
        enqueue_agent_task=enqueue,
        dispatch_service_restart=restart,
        enqueue_deployment=deploy,
    )
    if overrides.current.action_wait_seconds is not None:
        deps.action_wait_seconds = overrides.current.action_wait_seconds
        deps.action_poll_seconds = min(deps.action_poll_seconds, 0.05)
    return deps


class DiagnosisRunner:
    def __init__(self, resources: WorkerResources) -> None:
        self._res = resources
        self._config = overrides.current.config or load_ops_config()
        self._clients: OpsClients = overrides.current.clients or build_ops_clients(self._config)

    async def _publish(self, events: list[svc.PendingEvent]) -> None:
        await svc.publish_events(self._res.redis, events)

    async def run(self, task_id: uuid.UUID) -> str:
        factory = self._res.session_factory
        async with factory() as session:
            task = await session.get(AgentTask, task_id, with_for_update=True)
            if task is None:
                logger.warning("diagnosis_task_missing", task_id=str(task_id))
                return "missing"
            if task.task_type != DIAGNOSE_TASK_TYPE or task.status != "queued":
                return "skipped"
            incident_id = maintenance.incident_id_of(task)
            if incident_id is None:
                tasks.transition(
                    task,
                    "failed",
                    error=failure(
                        AGENT_ERROR, "診斷任務沒有對應的異常紀錄", detail_code="AI_AGENT_ERROR"
                    ),
                )
                await session.commit()
                return "failed"
            if task.cancel_requested:
                tasks.transition(task, "cancelled")
                events = await self._incomplete(session, incident_id, task.id, CANCELLED_REASON)
                await session.commit()
                await self._publish(events)
                return "cancelled"
            if not await acquire_slot(self._res, task.id, task.timeout_seconds):
                logger.info("diagnosis_task_deferred", task_id=str(task_id))
                return "queued"
            tasks.transition(task, "running")
            agent = None if task.agent_id is None else await session.get(Agent, task.agent_id)
            attempt = await session.scalar(
                select(func.max(AgentExecution.attempt)).where(AgentExecution.task_id == task.id)
            )
            execution = AgentExecution(
                task_id=task.id,
                attempt=int(attempt or 0) + 1,
                agent_code=task.agent_code,
                model_name=agent.model_name if agent else None,
                engine_version=engine_version(),
                status="running",
                log=[log_entry("status", status="running", incident_id=str(incident_id))],
            )
            session.add(execution)
            await session.flush()
            snapshot = DiagnosisSnapshot(
                task_id=task.id,
                incident_id=incident_id,
                budget_tokens=task.budget_tokens,
                note=(task.input or {}).get("note"),
            )
            timeout = task.timeout_seconds
            execution_id = execution.id
            model_name = execution.model_name
            await session.commit()

        try:
            with structlog.contextvars.bound_contextvars(
                agent_code=maintenance.MAINTENANCE_AGENT_CODE, incident_id=str(incident_id)
            ):
                return await self._execute(snapshot, execution_id, model_name, timeout_s=timeout)
        finally:
            await release_and_dispatch(self._res, task_id)

    async def _incomplete(
        self, session: Any, incident_id: uuid.UUID, task_id: uuid.UUID, reason: str
    ) -> list[svc.PendingEvent]:
        incident = await maintenance.lock_incident(session, incident_id)
        if incident is None:
            return []
        return await maintenance.mark_incomplete(session, incident, task_id, reason)

    async def _execute(
        self,
        snapshot: DiagnosisSnapshot,
        execution_id: uuid.UUID,
        model_name: str | None,
        *,
        timeout_s: int,
    ) -> str:
        runtime = DbMaintenanceRuntime(
            self._res,
            snapshot,
            execution_id=execution_id,
            model_name=model_name,
            clients=self._clients,
            config=self._config,
            deps=remediation_deps(self._res, self._config),
        )
        status = "succeeded"
        result_data: dict[str, Any] | None = None
        error: dict[str, Any] | None = None
        reason = ""
        try:
            result = await asyncio.wait_for(MAINTENANCE_AGENT.run(runtime), timeout=timeout_s)
            result_data = {"summary": result.summary, **result.data}
        except TaskCancelledError:
            status, reason = "cancelled", CANCELLED_REASON
        except TimeoutError:
            status = "failed"
            reason = f"超過 {timeout_s} 秒沒有完成（逾時）"
            error = failure(TIMEOUT, f"異常診斷{reason}，已停止", detail_code="AI_TASK_TIMEOUT")
        except BudgetExceededError as exc:
            status = "failed"
            reason = f"Token 預算用完（{exc.message}）"
            error = failure(BUDGET_EXCEEDED, exc.message, detail_code=exc.code)
        except AgentError as exc:
            status, reason = "failed", exc.message
            error = failure(AGENT_ERROR, exc.message, detail_code=exc.code)
        except GatewayError as exc:
            status = "failed"
            reason = f"模型呼叫失敗：{exc.message}"
            error = failure(reason_for_gateway_error(exc), reason, detail_code=exc.code)
        except Exception:
            logger.exception("diagnosis_crashed", task_id=str(snapshot.task_id))
            status, reason = "failed", "發生未預期的錯誤"
            error = failure(AGENT_ERROR, "異常診斷發生未預期的錯誤", detail_code="AI_AGENT_ERROR")
        await self._finish(snapshot, execution_id, status, result_data, error, reason)
        if status == "failed":
            await after_stage_failure(
                self._res, maintenance.MAINTENANCE_AGENT_CODE, (error or {}).get("detail_code")
            )
        return status

    async def _finish(
        self,
        snapshot: DiagnosisSnapshot,
        execution_id: uuid.UUID,
        status: str,
        result: dict[str, Any] | None,
        error: dict[str, Any] | None,
        reason: str,
    ) -> None:
        async with self._res.session_factory() as session:
            task = await session.get(AgentTask, snapshot.task_id, with_for_update=True)
            execution = await session.get(AgentExecution, execution_id, with_for_update=True)
            assert task is not None and execution is not None  # noqa: S101
            moment = datetime.now(UTC)
            if task.status == "running":
                tasks.transition(task, status, at=moment, result=result, error=error)
            execution.status = status
            execution.completed_at = moment
            execution.log = [*execution.log, log_entry("status", status=status, error=error)]
            incident = await maintenance.lock_incident(session, snapshot.incident_id)
            events: list[svc.PendingEvent] = []
            if incident is not None:
                if status == "succeeded":
                    events = await maintenance.finish_diagnosis(session, incident, snapshot.task_id)
                else:
                    events = await maintenance.mark_incomplete(
                        session, incident, snapshot.task_id, reason
                    )
            await session.commit()
        await self._publish(events)


async def requeue_stale_diagnoses(
    resources: WorkerResources, *, older_than: timedelta, moment: datetime | None = None
) -> list[uuid.UUID]:
    """排入超過 `older_than` 還在 queued 的診斷任務（沒有名額而延後、或 Celery 訊息遺失）。"""
    moment = moment or datetime.now(UTC)
    async with resources.session_factory() as session:
        rows = await session.scalars(
            select(AgentTask.id).where(
                AgentTask.task_type == DIAGNOSE_TASK_TYPE,
                AgentTask.status == "queued",
                AgentTask.created_at < moment - older_than,
            )
        )
        return list(rows)
