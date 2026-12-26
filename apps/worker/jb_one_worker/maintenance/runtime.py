"""`MaintenanceRuntime`（jb_one_agents 的 port）的資料庫實作（#57）。

- 模型呼叫：補上 model（`agents` 的 A12 設定）、metadata（task_id、agent_code=A12），經 AI Gateway；
  Token／成本累加到 `agent_executions`。每次呼叫前檢查取消（`cancel_requested`）與 Token 預算，
  呼叫後超過預算也停止（`BudgetExceededError`）——與 Phase 2 的 `DbAgentRuntime` 同一套規則。
  診斷任務沒有專案，不寫 `task_events`；進度寫在異常紀錄的時間軸。
- 唯讀查詢：Loki、Prometheus、部署紀錄經 `OpsClients`（監控元件查不到時丟
  `SourceUnavailableError`，Agent 照常診斷）；任務與執行紀錄只回中繼資料（狀態、錯誤、時間、
  Token），**不回 input／result、對話或需求內容**。ADR-0004：沒有任何讀正式資料的能力。
- 白名單動作：`app.services.remediation.service.run_action(triggered_by="agent")`，與人工按
  「執行建議的修復」同一條路徑（總開關、啟用、每小時上限、前置檢查、驗證、稽核）。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from app.core.ops_config import OpsConfig
from app.models import AgentExecution, AgentTask, Incident, IncidentEvent
from app.services import incidents as svc
from app.services import maintenance
from app.services.ops_clients import MonitoringUnavailableError, OpsClients
from app.services.ops_settings import load_settings
from app.services.remediation.base import RemediationDeps
from app.services.remediation.registry import ACTIONS
from app.services.remediation.service import UnknownActionError, run_action
from jb_one_agents.agents.maintenance import (
    ActionInfo,
    ActionOutcome,
    DeploymentRecord,
    IncidentContext,
    LogLine,
    MetricPoint,
    SourceUnavailableError,
    TaskExecutionRecord,
    TaskRecord,
)
from jb_one_llm import BudgetExceededError, GatewayRequest, GatewayResponse, RequestMetadata
from jb_one_worker.agent_runtime import TaskCancelledError, log_entry
from jb_one_worker.runtime import WorkerResources

LAST_STEPS = 5


@dataclass(frozen=True)
class DiagnosisSnapshot:
    task_id: uuid.UUID
    incident_id: uuid.UUID
    budget_tokens: int
    note: str | None


class DbMaintenanceRuntime:
    def __init__(
        self,
        resources: WorkerResources,
        task: DiagnosisSnapshot,
        *,
        execution_id: uuid.UUID,
        model_name: str | None,
        clients: OpsClients,
        config: OpsConfig,
        deps: RemediationDeps,
    ) -> None:
        self._res = resources
        self._task = task
        self._execution_id = execution_id
        self._model_name = model_name
        self._clients = clients
        self._config = config
        self._deps = deps
        self._used = 0

    @property
    def used_tokens(self) -> int:
        return self._used

    # ---- 模型呼叫 ----

    async def _check_cancelled(self) -> None:
        async with self._res.session_factory() as session:
            row = (
                await session.execute(
                    select(AgentTask.cancel_requested, AgentTask.status).where(
                        AgentTask.id == self._task.task_id
                    )
                )
            ).one_or_none()
        if row is None or row.cancel_requested or row.status != "running":
            raise TaskCancelledError(str(self._task.task_id))

    async def complete(self, request: GatewayRequest, *, step: str) -> GatewayResponse:
        await self._check_cancelled()
        remaining = self._task.budget_tokens - self._used
        if remaining <= 0:
            raise BudgetExceededError(
                f"異常診斷的 Token 預算（{self._task.budget_tokens}）已用完，任務停止"
            )
        prepared = request.model_copy(
            update={
                "model": request.model or self._model_name,
                "max_tokens": min(request.max_tokens, remaining),
                "metadata": RequestMetadata(
                    task_id=self._task.task_id,
                    agent_code=maintenance.MAINTENANCE_AGENT_CODE,
                    task_budget_remaining_tokens=remaining,
                ),
            }
        )
        try:
            response = await self._res.gateway.complete(prepared)
        except Exception as exc:
            await self.log("llm_error", step=step, code=getattr(exc, "code", type(exc).__name__))
            raise
        self._used += response.usage.input_tokens + response.usage.output_tokens
        await self._record_usage(response, step)
        if self._used > self._task.budget_tokens:
            raise BudgetExceededError(
                f"異常診斷已用 {self._used} Token，超過預算 {self._task.budget_tokens}，任務停止"
            )
        return response

    async def _record_usage(self, response: GatewayResponse, step: str) -> None:
        async with self._res.session_factory() as session:
            execution = await session.get(AgentExecution, self._execution_id, with_for_update=True)
            assert execution is not None  # noqa: S101
            execution.token_input += response.usage.input_tokens
            execution.token_output += response.usage.output_tokens
            execution.cost_twd = (execution.cost_twd or Decimal(0)) + (
                response.cost_twd or Decimal(0)
            )
            execution.log = [
                *execution.log,
                log_entry(
                    "llm_call",
                    step=step,
                    call_id=response.call_id,
                    provider=response.provider,
                    model=response.model,
                    input_tokens=response.usage.input_tokens,
                    output_tokens=response.usage.output_tokens,
                    cost_twd=None if response.cost_twd is None else str(response.cost_twd),
                    latency_ms=response.latency_ms,
                    stop_reason=response.stop_reason,
                    masked_hits=response.masked_hits,
                    tool_calls=[call.name for call in response.tool_calls],
                    stream=False,
                ),
            ]
            await session.commit()

    async def log(self, entry_type: str, **data: Any) -> None:
        async with self._res.session_factory() as session:
            execution = await session.get(AgentExecution, self._execution_id, with_for_update=True)
            if execution is None:
                return
            execution.log = [*execution.log, log_entry(entry_type, **data)]
            await session.commit()

    # ---- 異常紀錄、白名單、總開關 ----

    async def _incident(self, session: Any) -> Incident:
        incident = await session.get(Incident, self._task.incident_id)
        if incident is None:
            raise LookupError("找不到要診斷的異常紀錄")
        assert isinstance(incident, Incident)  # noqa: S101
        return incident

    async def load_incident(self) -> IncidentContext:
        async with self._res.session_factory() as session:
            incident = await self._incident(session)
            details = await session.scalar(
                select(IncidentEvent.payload)
                .where(
                    IncidentEvent.incident_id == incident.id,
                    IncidentEvent.type == "alert",
                    IncidentEvent.payload["kind"].astext.in_(("created", "merged")),
                )
                .order_by(IncidentEvent.id.desc())
                .limit(1)
            )
        raw = (details or {}).get("details")
        return IncidentContext(
            id=incident.id,
            rule_code=incident.rule_code,
            target=incident.target,
            severity=incident.severity,
            status=incident.status,
            source=incident.source,
            service=incident.service,
            application_id=incident.application_id,
            title=incident.title,
            summary=incident.summary,
            first_seen=incident.first_seen,
            last_seen=incident.last_seen,
            occurrence_count=incident.occurrence_count,
            details=raw if isinstance(raw, dict) else {},
            note=self._task.note,
            previous_diagnosis=incident.diagnosis if isinstance(incident.diagnosis, dict) else None,
        )

    async def available_actions(self) -> list[ActionInfo]:
        async with self._res.session_factory() as session:
            incident = await self._incident(session)
            settings = await load_settings(session, self._config)
            return [
                ActionInfo(
                    code=action.code,
                    name=action.name,
                    description=action.description,
                    target_type=action.target_type,
                    target_hint=action.target_hint,
                    enabled=settings.enabled(action.code),
                    suggested_target=action.suggest_target(incident),
                )
                for action in ACTIONS.values()
            ]

    async def auto_remediation_enabled(self) -> bool:
        async with self._res.session_factory() as session:
            return (await load_settings(session, self._config)).auto_remediation_enabled

    # ---- 唯讀查詢 ----

    async def query_logs(
        self,
        *,
        service: str,
        contains: str | None,
        level: str | None,
        start: datetime,
        end: datetime,
        limit: int,
    ) -> list[LogLine]:
        try:
            entries = await self._clients.loki.query_range(
                service=service, contains=contains, level=level, start=start, end=end, limit=limit
            )
        except MonitoringUnavailableError as exc:
            raise SourceUnavailableError(str(exc)) from None
        return [
            LogLine(at=e.at, service=service, level=e.labels.get("level"), line=e.line)
            for e in entries
        ]

    async def query_metrics(self, promql: str) -> list[MetricPoint]:
        try:
            samples = await self._clients.prometheus.query(promql)
        except MonitoringUnavailableError as exc:
            raise SourceUnavailableError(str(exc)) from None
        return [MetricPoint(labels=s.labels, value=s.value) for s in samples]

    async def query_task_records(
        self, *, task_id: uuid.UUID | None, agent_code: str | None, limit: int
    ) -> list[TaskRecord]:
        async with self._res.session_factory() as session:
            stmt = select(AgentTask)
            if task_id is not None:
                stmt = stmt.where((AgentTask.id == task_id) | (AgentTask.parent_task_id == task_id))
            if agent_code is not None:
                stmt = stmt.where(AgentTask.agent_code == agent_code)
            tasks = list(
                await session.scalars(
                    stmt.order_by(AgentTask.created_at.desc(), AgentTask.order_index).limit(limit)
                )
            )
            ids = [t.id for t in tasks]
            executions: dict[uuid.UUID, list[AgentExecution]] = {i: [] for i in ids}
            if ids:
                for row in await session.scalars(
                    select(AgentExecution)
                    .where(AgentExecution.task_id.in_(ids))
                    .order_by(AgentExecution.attempt)
                ):
                    executions[row.task_id].append(row)
        return [_task_record(t, executions.get(t.id, [])) for t in tasks]

    async def query_deployments(
        self, *, service: str | None, application_id: str | None, limit: int
    ) -> list[DeploymentRecord]:
        try:
            entries = await self._clients.deployments.recent(
                service=service, application_id=application_id, limit=limit
            )
        except MonitoringUnavailableError as exc:
            raise SourceUnavailableError(str(exc)) from None
        return [
            DeploymentRecord(
                id=e.id,
                service=e.service,
                application_id=e.application_id,
                version=e.version,
                environment=e.environment,
                status=e.status,
                deployed_at=e.deployed_at,
            )
            for e in entries
        ]

    # ---- 結果與白名單動作 ----

    async def report_diagnosis(self, report: dict[str, Any]) -> None:
        async with self._res.session_factory() as session:
            incident = await maintenance.lock_incident(session, self._task.incident_id)
            if incident is None:
                return
            events = await maintenance.save_report(session, incident, self._task.task_id, report)
            await session.commit()
        await svc.publish_events(self._res.redis, events)

    async def execute_action(self, code: str, target: str, reason: str) -> ActionOutcome:
        async def publish(events: list[svc.PendingEvent]) -> None:
            await svc.publish_events(self._res.redis, events)

        async with self._res.session_factory() as session:
            try:
                result = await run_action(
                    session,
                    self._deps,
                    self._config,
                    incident_id=self._task.incident_id,
                    code=code,
                    target=target,
                    triggered_by="agent",
                    task_id=self._task.task_id,
                    reason=reason,
                    publish=publish,
                )
            except UnknownActionError:
                return ActionOutcome(None, code, target, "refused", f"{code} 不是白名單動作", "")
            except (svc.IncidentClosedError, svc.IllegalTransitionError) as exc:
                await session.rollback()
                incident = await session.get(Incident, self._task.incident_id)
                status = "" if incident is None else incident.status
                return ActionOutcome(
                    None, code, target, "refused", f"異常狀態已變更，不執行（{exc}）", status
                )
            return ActionOutcome(
                remediation_id=result.action.id,
                action_code=code,
                target=result.action.target,
                status=result.status,  # type: ignore[arg-type]
                summary=result.summary,
                incident_status=result.incident.status,
            )


def _task_record(task: AgentTask, executions: list[AgentExecution]) -> TaskRecord:
    error = task.error or {}
    return TaskRecord(
        id=task.id,
        parent_task_id=task.parent_task_id,
        agent_code=task.agent_code,
        task_type=task.task_type,
        stage=task.stage,
        status=task.status,
        error_code=error.get("code") if isinstance(error, dict) else None,
        error_message=error.get("message") if isinstance(error, dict) else None,
        retry_count=task.retry_count,
        max_retries=task.max_retries,
        timeout_seconds=task.timeout_seconds,
        created_at=task.created_at,
        started_at=task.started_at,
        completed_at=task.completed_at,
        executions=tuple(
            TaskExecutionRecord(
                attempt=e.attempt,
                status=e.status,
                started_at=e.started_at,
                completed_at=e.completed_at,
                token_input=e.token_input,
                token_output=e.token_output,
                last_steps=tuple(
                    f"{entry.get('step')}:{entry.get('status')}"
                    for entry in (e.log or [])[-20:]
                    if isinstance(entry, dict) and entry.get("type") == "step"
                )[-LAST_STEPS:],
            )
            for e in executions
        ),
    )


def now() -> datetime:
    return datetime.now(UTC)
