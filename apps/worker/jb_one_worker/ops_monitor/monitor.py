"""偵測平台內部事件並建立異常（#48）。

- `scan_once`（beat 定期執行）：Agent 任務卡住（執行超過逾時 × 倍數）、AI Gateway 熔斷。
- `after_stage_failure`（runner 在階段失敗後呼叫）：同一個 Agent 連續失敗達門檻、熔斷。

熔斷只看得到「現在是否開路」，看不到開路時間：以 Redis 鎖（`SET NX EX 開路剩餘秒數`）確保同一次
熔斷只回報一次，鎖過期後再熔斷算新的一次觸發（合併到同一筆未關閉的異常、次數 +1）。

任何錯誤都只記日誌：偵測失敗不能影響任務執行。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.services import internal_incidents as internal
from app.services.incidents import PendingEvent, publish_events
from jb_one_worker.runtime import WorkerResources

logger = get_logger(__name__)

CIRCUIT_DETAIL_CODE = "AI_CIRCUIT_OPEN"


@dataclass(frozen=True)
class ScanResult:
    stuck: int
    circuits: int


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
    return ScanResult(stuck=len(stuck), circuits=len(circuits))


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
