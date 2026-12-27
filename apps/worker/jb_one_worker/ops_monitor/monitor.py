"""偵測平台內部事件並建立異常（#48）。

- `scan_once`（beat 定期執行）：Agent 任務卡住（執行超過逾時 × 倍數）、AI Gateway 熔斷。
- `after_stage_failure`（runner 在階段失敗後呼叫）：同一個 Agent 連續失敗達門檻、熔斷。
- `schedule_diagnoses`（`scan_once` 的一步，#57）：A12 啟用時替 medium 以上的新異常排診斷、
  重新排入卡在 queued 的診斷任務；A12 停用時什麼都不做。
- `deliver_notifications`（`scan_once` 最後一步，P7-h #60）：寄出異常的 Teams／Email 待寄清單
  （`incident_notifications`，依維運設定的通知路由在異常建立時寫入），見
  `app.services.incident_delivery`。

熔斷只看得到「現在是否開路」，看不到開路時間：以 Redis 鎖（`SET NX EX 開路剩餘秒數`）確保同一次
熔斷只回報一次，鎖過期後再熔斷算新的一次觸發（合併到同一筆未關閉的異常、次數 +1）。

任何錯誤都只記日誌：偵測失敗不能影響任務執行。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import IntegrationsSettings, NotificationSettings
from app.core.logging import get_logger
from app.services import internal_incidents as internal
from app.services.incident_delivery import deliver_pending
from app.services.incidents import PendingEvent, publish_events
from app.services.integration_crypto import build_cipher
from app.services.integration_probe import ConnectionProber
from jb_one_worker.runtime import WorkerResources

logger = get_logger(__name__)

CIRCUIT_DETAIL_CODE = "AI_CIRCUIT_OPEN"


STALE_DIAGNOSIS = timedelta(seconds=60)


@dataclass(frozen=True)
class ScanResult:
    stuck: int
    circuits: int
    diagnoses: int = 0
    notifications: int = 0


class IncidentNotifySettings(IntegrationsSettings, NotificationSettings):
    """寄異常通知用（P7-h #60）：外部連線的加密金鑰、通知設定（改寄、白名單）、連結網址。"""

    frontend_url: str = Field(
        default="http://localhost:3000", description="通知裡「開啟」連結的後備網址"
    )


def _guard_key(resources: WorkerResources, provider: str) -> str:
    return f"{resources.settings.task_redis_key_prefix}:incident-guard:circuit:{provider}"


async def report_open_circuits(
    session: AsyncSession, resources: WorkerResources
) -> list[PendingEvent]:
    events: list[PendingEvent] = []
    for status in await resources.gateway.provider_statuses():
        if not status.implemented or status.circuit_open_seconds <= 0:
            continue
        token = uuid.uuid4().hex
        acquired = await resources.redis.set(
            _guard_key(resources, status.name), token, nx=True, ex=status.circuit_open_seconds
        )
        if not acquired:
            continue
        events += await internal.report_circuit_open(
            session, status.name, open_seconds=status.circuit_open_seconds, occurrence_key=token
        )
    return events


async def scan_once(resources: WorkerResources, *, moment: datetime | None = None) -> ScanResult:
    async with resources.session_factory() as session:
        stuck = await internal.report_stuck_tasks(session, moment=moment)
        circuits = await report_open_circuits(session, resources)
        await session.commit()
    await publish_events(resources.redis, [*stuck, *circuits])
    diagnoses = await schedule_diagnoses(resources)
    delivered = await deliver_notifications(resources)
    return ScanResult(
        stuck=len(stuck), circuits=len(circuits), diagnoses=diagnoses, notifications=delivered
    )


async def deliver_notifications(
    resources: WorkerResources,
    *,
    settings: IncidentNotifySettings | None = None,
    prober: ConnectionProber | None = None,
) -> int:
    """寄出異常的 Teams／Email 待寄清單；回傳處理的筆數。失敗只記日誌（P7-h #60）。"""
    try:
        config = settings or IncidentNotifySettings()
        report = await deliver_pending(
            resources.session_factory,
            config,
            build_cipher(config),
            prober or ConnectionProber(config),
            link_base=config.link_base(config.frontend_url),
        )
    except Exception:
        logger.exception("incident_notification_round_failed")
        return 0
    return report.sent + report.failed + report.skipped + report.retrying


async def schedule_diagnoses(resources: WorkerResources) -> int:
    """A12 自動診斷（#57）：排新的、重新排入卡在 queued 的；失敗只記日誌。回傳排入的任務數。"""
    from app.core.ops_config import load_ops_config
    from app.services import maintenance
    from jb_one_worker.maintenance import overrides
    from jb_one_worker.maintenance.runner import requeue_stale_diagnoses
    from jb_one_worker.maintenance.tasks import enqueue_diagnosis

    try:
        config = overrides.current.config or load_ops_config()
        async with resources.session_factory() as session:
            requests = await maintenance.schedule_auto_diagnoses(session, config)
            await session.commit()
        await publish_events(resources.redis, [e for r in requests for e in r.events])
        task_ids = [r.task.id for r in requests]
        task_ids += [
            t
            for t in await requeue_stale_diagnoses(resources, older_than=STALE_DIAGNOSIS)
            if t not in task_ids
        ]
    except Exception:
        logger.exception("diagnosis_schedule_failed")
        return 0
    for task_id in task_ids:
        try:
            enqueue_diagnosis(task_id)
        except Exception:
            logger.exception("diagnosis_enqueue_failed", task_id=str(task_id))
    return len(task_ids)


async def after_stage_failure(
    resources: WorkerResources, agent_code: str, detail_code: str | None
) -> None:
    try:
        async with resources.session_factory() as session:
            events = await internal.report_agent_failures(session, agent_code)
            if detail_code == CIRCUIT_DETAIL_CODE:
                events += await report_open_circuits(session, resources)
            await session.commit()
        await publish_events(resources.redis, events)
    except Exception:
        logger.exception("stage_failure_incident_check_failed", agent_code=agent_code)
