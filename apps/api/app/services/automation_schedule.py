"""平台排程（P6-b，#62）：cron 驗證、下次觸發時間、到期流程發 `schedule.tick`。

排程放在事件投遞程序（`jb_one_worker.dispatcher`）的迴圈裡，
每 `AUTOMATION_SCHEDULE_INTERVAL_SECONDS`（預設 30 秒）呼叫一次 `run_due_schedules`，
不用 Celery beat：

1. 撈 `status='active' AND next_run_at <= now` 的流程（部分索引 `ix_automation_flows_due`）；
2. 每條各一個交易：`UPDATE … SET next_run_at = :new WHERE id = :id AND status = 'active'
   AND next_run_at = :old`（樂觀鎖：多個投遞程序同時跑，只有一個更新得到，只發一次）；
3. 更新到的才 `emit_event("schedule.tick", target_flow_id=流程)`，
   和推進 `next_run_at` 同一個交易 commit。

**錯過不補發**：`:new` 是「現在之後」的下一個觸發時間；投遞程序停了一小時，恢復後每條流程只發一次。
cron 以 `AUTOMATION_SCHEDULE_TIMEZONE`（預設 Asia/Taipei）解讀，資料庫存 UTC。
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from croniter import croniter
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import AutomationSettings
from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import AutomationFlow, Project
from app.schemas.common import ErrorCode
from app.services.events import SCHEDULE_TICK, emit_event

logger = get_logger(__name__)

DEFAULT_TIMEZONE = "Asia/Taipei"
_FIELD = re.compile(r"^[0-9*/,\-]+$")
_CRON_ERROR = "cron 格式錯誤：需要 5 個欄位（分 時 日 月 週）"


def normalize_cron(expr: str) -> str:
    """只接受 5 欄位的數字 cron（不接受 `@daily`、英文月份或秒欄位）；回傳以單一空白連接的字串。"""
    parts = expr.split()
    normalized = " ".join(parts)
    if (
        len(parts) != 5
        or not all(_FIELD.fullmatch(part) for part in parts)
        or not croniter.is_valid(normalized)
    ):
        raise AppError(422, ErrorCode.VALIDATION_ERROR, _CRON_ERROR)
    return normalized


def next_fire(expr: str, timezone: str, after: datetime) -> datetime:
    """`after` 之後（嚴格晚於）的下一個觸發時間，回傳 UTC。"""
    local = after.astimezone(ZoneInfo(timezone))
    upcoming: datetime = croniter(expr, local).get_next(datetime)
    return upcoming.astimezone(UTC)


async def _tick_one(
    session: AsyncSession,
    flow_id: uuid.UUID,
    cron: str,
    expected: datetime,
    *,
    timezone: str = DEFAULT_TIMEZONE,
    now: datetime | None = None,
) -> bool:
    """推進一條流程的 `next_run_at` 並發 tick（不 commit）。

    別人已經推進過（樂觀鎖失敗）或流程已不是 active 時回 False。
    """
    moment = now or datetime.now(UTC)
    upcoming = next_fire(cron, timezone, max(moment, expected))
    row = (
        await session.execute(
            update(AutomationFlow)
            .where(
                AutomationFlow.id == flow_id,
                AutomationFlow.status == "active",
                AutomationFlow.next_run_at == expected,
            )
            .values(next_run_at=upcoming)
            .returning(AutomationFlow.project_id, AutomationFlow.name)
            .execution_options(synchronize_session=False)
        )
    ).one_or_none()
    if row is None:
        return False
    project_id, flow_name = row
    project_name = await session.scalar(select(Project.name).where(Project.id == project_id))
    await emit_event(
        session,
        SCHEDULE_TICK,
        project_id=project_id,
        actor_user_id=None,
        target_flow_id=flow_id,
        occurred_at=moment,
        data={
            "flow_id": flow_id,
            "flow_name": flow_name,
            "scheduled_for": expected.isoformat(),
            "project": {"id": project_id, "name": project_name},
        },
    )
    return True


async def run_due_schedules(
    factory: async_sessionmaker[AsyncSession],
    settings: AutomationSettings,
    *,
    now: datetime | None = None,
    limit: int = 100,
) -> list[uuid.UUID]:
    """為到期的排程流程各發一次 tick，回傳有發的流程 ID。"""
    moment = now or datetime.now(UTC)
    async with factory() as session:
        due = (
            await session.execute(
                select(AutomationFlow.id, AutomationFlow.cron, AutomationFlow.next_run_at)
                .where(
                    AutomationFlow.status == "active",
                    AutomationFlow.next_run_at.is_not(None),
                    AutomationFlow.next_run_at <= moment,
                )
                .order_by(AutomationFlow.next_run_at)
                .limit(limit)
            )
        ).all()
    fired: list[uuid.UUID] = []
    for flow_id, cron, expected in due:
        if cron is None or expected is None:
            continue
        async with factory() as session:
            try:
                ticked = await _tick_one(
                    session,
                    flow_id,
                    cron,
                    expected,
                    timezone=settings.automation_schedule_timezone,
                    now=moment,
                )
            except Exception:
                await session.rollback()
                logger.exception("automation_schedule_tick_failed", flow_id=str(flow_id))
                continue
            if ticked:
                await session.commit()
                fired.append(flow_id)
    return fired
