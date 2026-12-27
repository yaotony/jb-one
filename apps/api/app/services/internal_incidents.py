"""平台內部事件建立異常（#48）：任務卡住、Agent 連續失敗、AI Gateway 熔斷、備份失敗。

這些事件不經 Prometheus，由 worker（與 api 的備份觸發失敗路徑）直接呼叫，最後都走
`incidents.report_incident`（同一個建立／合併邏輯）。

- 一律用 savepoint 包起來（`report_safely`）：建立異常失敗只記日誌，不影響原本的流程
  （任務失敗、備份失敗照常寫入）。
- 閾值與開關讀 `alert_rules`（規則停用時直接略過，不做查詢）。
- 呼叫端在自己的交易 commit 後，用 `incidents.publish_events` 推 SSE。

| 規則 | 目標（指紋的一部分） | 同一次觸發（occurrence_key） |
|---|---|---|
| `task_stuck` | 父任務 id | 卡住的那次執行（agent_executions.id）；之後每次掃描只更新 last_seen |
| `agent_consecutive_failures` | agent_code | 最新一次失敗的執行；之後每多失敗一次 +1 |
| `gateway_circuit_open` | provider | 呼叫端給（worker 以 Redis 鎖確保同一次熔斷只回報一次） |
| `backup_failed` | 備份種類（postgres、gitea） | 備份紀錄 id |
| `app_unhealthy`（P7-h #60） | `production/<應用代碼>` | 這一段連續失敗的開始時間 |
| `code_service_unhealthy`（P7-h #60） | `production/<應用代碼>/<服務>` | 同上 |
| `app_observation_failed`（P7-h #60） | `production/<應用代碼>` | 觀察期紀錄 id |

應用層的三條由 `jb_one_worker.observation` 每一輪檢查呼叫（`report_app_health`）；恢復時呼叫
`recover_app_health`（只標「來源已恢復」，不關閉異常，與 Alertmanager 的恢復相同）。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.models import AgentExecution, AgentTask, BackupRun
from app.services.alert_rule_catalog import (
    AGENT_CONSECUTIVE_FAILURES,
    BACKUP_FAILED,
    GATEWAY_CIRCUIT_OPEN,
    RULES_BY_CODE,
    TASK_STUCK,
)
from app.services.alert_rules import effective_thresholds, load_rule
from app.services.incidents import (
    IncidentSignal,
    PendingEvent,
    ReportOutcome,
    mark_recovered,
    report_incident,
)

logger = get_logger(__name__)

BACKUP_KIND_LABELS = {"postgres": "平台資料庫", "gitea": "Gitea", "registry": "image registry "}


async def report_safely(session: AsyncSession, signal: IncidentSignal) -> ReportOutcome | None:
    """在 savepoint 裡建立異常；失敗回 None（只記日誌，外層交易不受影響）。"""
    try:
        async with session.begin_nested():
            return await report_incident(session, signal)
    except Exception:
        logger.exception("internal_incident_report_failed", rule_code=signal.rule_code)
        return None


def _events(outcome: ReportOutcome | None) -> list[PendingEvent]:
    return [] if outcome is None else outcome.events


async def _thresholds(session: AsyncSession, code: str) -> dict[str, float] | None:
    """規則啟用時回傳生效的閾值；停用回 None。表裡沒有（seed 沒跑）時用預設值。"""
    definition = RULES_BY_CODE[code]
    rule = await load_rule(session, code)
    if rule is not None and not rule.enabled:
        return None
    return effective_thresholds(definition, rule.thresholds if rule is not None else {})


# ---- 備份失敗 ----


async def report_backup_failure(session: AsyncSession, run: BackupRun) -> list[PendingEvent]:
    """備份紀錄已標成 failed（`backups.mark_failed`）之後呼叫，同一個交易。"""
    label = BACKUP_KIND_LABELS.get(run.kind, run.kind)
    outcome = await report_safely(
        session,
        IncidentSignal(
            rule_code=BACKUP_FAILED,
            target=run.kind,
            title=f"{label}備份失敗",
            summary=run.error,
            service="ops-worker",
            occurrence_key=str(run.id),
            details={"backup_run_id": str(run.id), "trigger": run.trigger, "error": run.error},
        ),
    )
    return _events(outcome)


# ---- Agent 任務卡住 ----


@dataclass(frozen=True)
class StuckTask:
    parent_id: uuid.UUID
    child_id: uuid.UUID
    execution_id: uuid.UUID
    agent_code: str
    stage: str | None
    name: str
    timeout_seconds: int
    started_at: datetime


async def find_stuck_tasks(
    session: AsyncSession, *, multiplier: float, moment: datetime
) -> list[StuckTask]:
    """執行中的階段，這次執行已經跑超過「該階段逾時 × 倍數」。"""
    rows = await session.execute(
        select(AgentExecution, AgentTask)
        .join(AgentTask, AgentTask.id == AgentExecution.task_id)
        .where(AgentExecution.status == "running", AgentTask.status == "running")
    )
    stuck: list[StuckTask] = []
    for execution, task in rows.all():
        limit = timedelta(seconds=task.timeout_seconds * multiplier)
        if execution.started_at > moment - limit:
            continue
        stuck.append(
            StuckTask(
                parent_id=task.parent_task_id or task.id,
                child_id=task.id,
                execution_id=execution.id,
                agent_code=task.agent_code,
                stage=task.stage,
                name=task.name,
                timeout_seconds=task.timeout_seconds,
                started_at=execution.started_at,
            )
        )
    return stuck


async def report_stuck_tasks(
    session: AsyncSession, *, moment: datetime | None = None
) -> list[PendingEvent]:
    thresholds = await _thresholds(session, TASK_STUCK)
    if thresholds is None:
        return []
    moment = moment or datetime.now(UTC)
    multiplier = thresholds["timeout_multiplier"]
    events: list[PendingEvent] = []
    for item in await find_stuck_tasks(session, multiplier=multiplier, moment=moment):
        minutes = int((moment - item.started_at).total_seconds() // 60)
        outcome = await report_safely(
            session,
            IncidentSignal(
                rule_code=TASK_STUCK,
                target=str(item.parent_id),
                title=f"Agent 任務卡住：{item.name}",
                summary=(
                    f"{item.name}（{item.agent_code}）已執行 {minutes} 分鐘，超過逾時設定"
                    f" {item.timeout_seconds} 秒的 {multiplier:g} 倍"
                ),
                service="worker",
                occurrence_key=str(item.execution_id),
                task_id=item.parent_id,
                details={
                    "task_id": str(item.parent_id),
                    "stage_task_id": str(item.child_id),
                    "execution_id": str(item.execution_id),
                    "agent_code": item.agent_code,
                    "stage": item.stage,
                    "timeout_seconds": item.timeout_seconds,
                    "started_at": item.started_at.isoformat(),
                },
                observed_at=moment,
            ),
        )
        events += _events(outcome)
    return events


# ---- 同一個 Agent 連續失敗 ----


async def recent_executions(
    session: AsyncSession, agent_code: str, limit: int
) -> list[AgentExecution]:
    rows = await session.scalars(
        select(AgentExecution)
        .where(AgentExecution.agent_code == agent_code, AgentExecution.status != "running")
        .order_by(AgentExecution.started_at.desc(), AgentExecution.id.desc())
        .limit(limit)
    )
    return list(rows)


async def report_agent_failures(session: AsyncSession, agent_code: str) -> list[PendingEvent]:
    """最近 N 次（已結束的）執行都是 failed 時建立或合併異常（N＝規則的 count）。"""
    thresholds = await _thresholds(session, AGENT_CONSECUTIVE_FAILURES)
    if thresholds is None:
        return []
    count = int(thresholds["count"])
    executions = await recent_executions(session, agent_code, count)
    if len(executions) < count or any(e.status != "failed" for e in executions):
        return []
    latest = executions[0]
    outcome = await report_safely(
        session,
        IncidentSignal(
            rule_code=AGENT_CONSECUTIVE_FAILURES,
            target=agent_code,
            title=f"Agent 連續失敗：{agent_code}",
            summary=f"{agent_code} 最近 {count} 次執行都失敗",
            service="worker",
            occurrence_key=str(latest.id),
            task_id=None,
            details={
                "agent_code": agent_code,
                "count": count,
                "execution_ids": [str(e.id) for e in executions],
                "task_ids": sorted({str(e.task_id) for e in executions}),
            },
        ),
    )
    return _events(outcome)


# ---- AI Gateway 熔斷 ----


async def report_circuit_open(
    session: AsyncSession, provider: str, *, open_seconds: int, occurrence_key: str | None = None
) -> list[PendingEvent]:
    if await _thresholds(session, GATEWAY_CIRCUIT_OPEN) is None:
        return []
    outcome = await report_safely(
        session,
        IncidentSignal(
            rule_code=GATEWAY_CIRCUIT_OPEN,
            target=provider,
            title=f"AI Gateway 熔斷：{provider}",
            summary=f"AI Gateway 對 {provider} 連續失敗，暫停呼叫約 {open_seconds} 秒",
            service="ai-gateway",
            occurrence_key=occurrence_key or uuid.uuid4().hex,
            details={"provider": provider, "open_seconds": open_seconds},
        ),
    )
    return _events(outcome)


# ---- 應用層健康（P7-h #60）----


async def rule_enabled(session: AsyncSession, code: str) -> bool:
    return await _thresholds(session, code) is not None


async def failure_threshold(session: AsyncSession, code: str) -> int | None:
    """`app_unhealthy`／`code_service_unhealthy` 的連續失敗門檻；規則停用回 None。"""
    thresholds = await _thresholds(session, code)
    if thresholds is None:
        return None
    return max(1, int(thresholds.get("count", 3)))


async def report_app_health(
    session: AsyncSession,
    *,
    rule_code: str,
    target: str,
    application_id: uuid.UUID,
    title: str,
    summary: str,
    occurrence_key: str,
    details: dict[str, object],
) -> ReportOutcome | None:
    """應用層的三條規則共用；規則停用時略過（回 None）。"""
    if not await rule_enabled(session, rule_code):
        return None
    definition = RULES_BY_CODE[rule_code]
    return await report_safely(
        session,
        IncidentSignal(
            rule_code=rule_code,
            target=target,
            title=title,
            summary=summary,
            service=definition.service,
            application_id=application_id,
            occurrence_key=occurrence_key,
            details=details,
        ),
    )


async def recover_app_health(
    session: AsyncSession, rule_code: str, target: str
) -> list[PendingEvent]:
    """健康檢查恢復：未關閉的異常標「來源已恢復」（不關閉）。"""
    try:
        async with session.begin_nested():
            event = await mark_recovered(session, rule_code, target)
    except Exception:
        logger.exception("internal_incident_recover_failed", rule_code=rule_code)
        return []
    return [] if event is None else [event]
