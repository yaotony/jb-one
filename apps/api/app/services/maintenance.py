"""Maintenance Agent（A12）的診斷任務與異常紀錄的連動（#57）。api 與 worker 共用。

**診斷任務**沿用 Phase 2 的任務機制（`agent_tasks`／`agent_executions`：Token 預算、逾時、取消）：
單層任務（task_type＝diagnose、agent_code＝A12，沒有專案與對話），`input.incident_id` 指向
異常紀錄，`incidents.diagnosis_task_id` 指向最近一次任務，時間軸事件也帶 `task_id`，兩邊互相連結。

- `request_diagnosis`：建立診斷任務並把異常轉 diagnosing（自動：open → diagnosing；
  重新診斷：acknowledged／waiting_human → diagnosing），時間軸 `diagnosis_requested`。
  A12 沒啟用 → `MaintenanceUnavailableError`；已有進行中的診斷 → `DiagnosisInProgressError`。
- `schedule_auto_diagnoses`：medium 以上、仍是 open、還沒診斷過、建立不超過
  `OPS_AUTO_DIAGNOSE_WINDOW_SECONDS` 的異常自動排診斷（worker 每次掃描、webhook 建立後各呼叫一次）。
  A12 停用時什麼都不做——異常照常建立，只是沒有診斷任務。與 A12 自己有關的異常
  （A12 連續失敗、診斷任務卡住）不自動診斷，避免自己診斷自己的迴圈。
- `save_report`／`finish_diagnosis`／`mark_incomplete`：worker 寫入診斷、收尾（仍在 diagnosing
  就轉 waiting_human 並通知）、診斷未完成（逾時、預算用完、取消、錯誤）。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ops_config import OpsConfig
from app.models import Agent, AgentTask, Incident
from app.services import incidents as svc
from app.services.alert_rule_catalog import AGENT_CONSECUTIVE_FAILURES, TASK_STUCK
from app.services.ops_settings import load_settings
from jb_one_agents.agents import DIAGNOSE_TASK_TYPE, MAINTENANCE_AGENT
from jb_one_agents.agents.maintenance import (
    CATEGORY_LABELS,
    DECISION_LABELS,
    MaintenanceReport,
    report_dict,
)

MAINTENANCE_AGENT_CODE = MAINTENANCE_AGENT.code
DIAGNOSE_TASK_NAME = "異常診斷"
AUTO_SEVERITIES = ("medium", "high", "critical")
ACTIVE_TASK_STATUSES = ("queued", "running")
AUTO_BATCH = 20

Trigger = Literal["auto", "user"]


class MaintenanceUnavailableError(Exception):
    """A12 沒有實作或沒有啟用。"""


class DiagnosisInProgressError(Exception):
    def __init__(self, task_id: uuid.UUID) -> None:
        super().__init__("這筆異常已有進行中的診斷")
        self.task_id = task_id


@dataclass
class DiagnosisRequest:
    task: AgentTask
    events: list[svc.PendingEvent] = field(default_factory=list)


@dataclass(frozen=True)
class MaintenanceStatus:
    agent_enabled: bool
    auto_remediation_enabled: bool


async def maintenance_agent(session: AsyncSession) -> Agent | None:
    agent: Agent | None = await session.scalar(
        select(Agent).where(Agent.code == MAINTENANCE_AGENT_CODE)
    )
    return agent


def is_enabled(agent: Agent | None) -> bool:
    return agent is not None and agent.implemented and agent.status == "enabled"


async def maintenance_status(session: AsyncSession, config: OpsConfig) -> MaintenanceStatus:
    settings = await load_settings(session, config)
    return MaintenanceStatus(
        agent_enabled=is_enabled(await maintenance_agent(session)),
        auto_remediation_enabled=settings.auto_remediation_enabled,
    )


async def active_diagnosis(session: AsyncSession, incident: Incident) -> AgentTask | None:
    if incident.diagnosis_task_id is None:
        return None
    task = await session.get(AgentTask, incident.diagnosis_task_id)
    if task is None or task.status not in ACTIVE_TASK_STATUSES:
        return None
    return task


def incident_id_of(task: AgentTask) -> uuid.UUID | None:
    raw = (task.input or {}).get("incident_id")
    try:
        return uuid.UUID(str(raw)) if raw else None
    except ValueError:
        return None


async def request_diagnosis(
    session: AsyncSession,
    incident: Incident,
    *,
    trigger: Trigger,
    note: str | None = None,
    requested_by: uuid.UUID | None = None,
) -> DiagnosisRequest:
    """建立診斷任務（在呼叫端的交易裡；呼叫端要先鎖住異常，commit 後排入 Celery）。"""
    agent = await maintenance_agent(session)
    if not is_enabled(agent):
        raise MaintenanceUnavailableError
    assert agent is not None  # noqa: S101
    if svc.is_closed(incident):
        raise svc.IncidentClosedError
    active = await active_diagnosis(session, incident)
    if active is not None:
        raise DiagnosisInProgressError(active.id)
    actor: svc.Actor = "user" if trigger == "user" else "system"
    events: list[svc.PendingEvent] = []
    task = AgentTask(
        project_id=None,
        conversation_id=None,
        parent_task_id=None,
        agent_id=agent.id,
        agent_code=MAINTENANCE_AGENT_CODE,
        created_by=requested_by,
        task_type=DIAGNOSE_TASK_TYPE,
        stage=None,
        name=DIAGNOSE_TASK_NAME,
        order_index=0,
        implemented=True,
        status="queued",
        input={"incident_id": str(incident.id), "trigger": trigger, "note": note},
        budget_tokens=agent.token_budget,
        timeout_seconds=agent.timeout_seconds,
        max_retries=0,
        retry_count=0,
        cancel_requested=False,
    )
    session.add(task)
    await session.flush()
    if incident.status != "diagnosing":
        events.append(
            await svc.transition(
                session,
                incident,
                "diagnosing",
                actor=actor,
                actor_user_id=requested_by,
                note="Maintenance Agent 開始診斷" if trigger == "auto" else note,
                task_id=task.id,
            )
        )
    incident.diagnosis_task_id = task.id
    events.append(
        await svc.record_event(
            session,
            incident,
            type_="diagnosis",
            kind="diagnosis_requested",
            actor=actor,
            actor_user_id=requested_by,
            task_id=task.id,
            trigger=trigger,
            note=note,
        )
    )
    return DiagnosisRequest(task, events)


async def _is_self_referential(session: AsyncSession, incident: Incident) -> bool:
    if (
        incident.rule_code == AGENT_CONSECUTIVE_FAILURES
        and incident.target == MAINTENANCE_AGENT_CODE
    ):
        return True
    if incident.rule_code == TASK_STUCK:
        try:
            task_id = uuid.UUID(incident.target)
        except ValueError:
            return False
        task_type = await session.scalar(select(AgentTask.task_type).where(AgentTask.id == task_id))
        return task_type == DIAGNOSE_TASK_TYPE
    return False


async def schedule_auto_diagnoses(
    session: AsyncSession, config: OpsConfig, *, moment: datetime | None = None
) -> list[DiagnosisRequest]:
    """替符合條件的新異常排診斷（在呼叫端的交易裡；commit 後把 `task.id` 排入 Celery）。"""
    if not is_enabled(await maintenance_agent(session)):
        return []
    moment = moment or datetime.now(UTC)
    window = timedelta(seconds=config.ops_auto_diagnose_window_seconds)
    rows = await session.scalars(
        select(Incident)
        .where(
            Incident.status == "open",
            Incident.severity.in_(AUTO_SEVERITIES),
            Incident.diagnosis_task_id.is_(None),
            Incident.created_at >= moment - window,
        )
        .order_by(Incident.created_at)
        .limit(AUTO_BATCH)
        .with_for_update(skip_locked=True)
    )
    requests: list[DiagnosisRequest] = []
    for incident in list(rows):
        if await _is_self_referential(session, incident):
            continue
        requests.append(await request_diagnosis(session, incident, trigger="auto"))
    return requests


# ---- worker 寫回結果 ----


async def lock_incident(session: AsyncSession, incident_id: uuid.UUID) -> Incident | None:
    incident: Incident | None = await session.scalar(
        select(Incident).where(Incident.id == incident_id).with_for_update()
    )
    return incident


async def save_report(
    session: AsyncSession, incident: Incident, task_id: uuid.UUID, report: dict[str, Any]
) -> list[svc.PendingEvent]:
    """Agent 的診斷寫進 `incidents.diagnosis` 與時間軸（`diagnosis_completed`）。"""
    stored = {**report, "task_id": str(task_id)}
    incident.diagnosis = stored
    diagnosis = stored.get("diagnosis") or {}
    return [
        await svc.record_event(
            session,
            incident,
            type_="diagnosis",
            kind="diagnosis_completed",
            actor="agent",
            task_id=task_id,
            category=diagnosis.get("category"),
            category_label=CATEGORY_LABELS.get(str(diagnosis.get("category"))),
            summary=diagnosis.get("summary"),
            root_cause=diagnosis.get("root_cause"),
            confidence=diagnosis.get("confidence"),
            decision=stored.get("decision"),
            decision_label=DECISION_LABELS.get(str(stored.get("decision"))),
            needs_data_reason=stored.get("needs_data_reason"),
            auto_remediation=stored.get("auto_remediation"),
        )
    ]


def escalation_note(report: dict[str, Any] | None) -> str:
    """診斷結束但異常還在 diagnosing（沒有執行白名單動作）時，轉人工的原因。"""
    report = report or {}
    decision = report.get("decision")
    if decision == "needs_data":
        reason = report.get("needs_data_reason") or "需要看實際資料才能判斷"
        return f"Maintenance Agent 判斷需要看實際資料：{reason}；交人工處理"
    if decision == "remediate" and report.get("auto_remediation") == "paused":
        return "自動修復已暫停（總開關關閉），Agent 只提供診斷與建議的修復，請人工決定是否執行"
    if decision == "remediate":
        return "建議的白名單動作沒有自動執行，請人工決定是否執行"
    return "Maintenance Agent 建議人工處置，請依診斷結論的步驟處理"


async def finish_diagnosis(
    session: AsyncSession, incident: Incident, task_id: uuid.UUID
) -> list[svc.PendingEvent]:
    """診斷任務成功結束：異常還在 diagnosing（沒有自動修復）就轉 waiting_human 並通知。"""
    if incident.status != "diagnosing":
        return []
    return await svc.escalate_to_human(
        session, incident, escalation_note(incident.diagnosis), actor="agent", task_id=task_id
    )


async def mark_incomplete(
    session: AsyncSession, incident: Incident, task_id: uuid.UUID, reason: str
) -> list[svc.PendingEvent]:
    """診斷未完成（逾時、預算用完、取消、錯誤）：寫「診斷未完成」並轉 waiting_human、通知。"""
    previous = incident.diagnosis if isinstance(incident.diagnosis, dict) else {}
    report = MaintenanceReport(
        status="incomplete",
        task_id=str(task_id),
        updated_at=datetime.now(UTC).isoformat(),
        incomplete_reason=reason,
    )
    stored = report_dict(report)
    stored["executed_actions"] = previous.get("executed_actions", [])
    incident.diagnosis = stored
    events = [
        await svc.record_event(
            session,
            incident,
            type_="diagnosis",
            kind="diagnosis_incomplete",
            actor="agent",
            task_id=task_id,
            reason=reason,
        )
    ]
    if incident.status == "diagnosing":
        events += await svc.escalate_to_human(
            session, incident, f"診斷未完成：{reason}；交人工處理", actor="agent", task_id=task_id
        )
    return events
