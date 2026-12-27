"""Dashboard 的應用數字（P5-f #78）：QA 通過率、本月部署數、本月回復數。

範圍是目前使用者看得到的應用（`application_visibility`）；一個應用都看不到時回 `None`，
呼叫端不放這三個欄位。「本月」以台灣時間（UTC+8，沒有日光節約）的月初到下月初計算。

- QA 通過率：本月結束（`completed_at`）的 QA 執行中 `passed ÷ (passed + failed)`，
  `error`、`cancelled` 不計入；分母為 0 時是 `None`。
- 本月部署數：本月完成（`completed_at`）、成功的部署，依環境；
  回復部署（`rollback_from` 非 NULL）不算。
- 本月回復數：本月建立（`created_at`）的回復部署，不分狀態、不分環境；
  `triggered_by=auto_rollback` 算自動，`triggered_by=user` 算手動。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser
from app.core.errors import AppError
from app.core.timezone import TAIPEI
from app.models import Application, Deployment, QaRun
from app.schemas.project import DeploymentsMonth, RollbacksMonth
from app.services.applications import application_visibility


@dataclass(frozen=True)
class AppFigures:
    qa_pass_rate_month: float | None
    deployments_month: DeploymentsMonth
    rollbacks_month: RollbacksMonth


def month_range(now: datetime | None = None) -> tuple[datetime, datetime]:
    """台灣時間「本月」的 [月初, 下月初)，以 UTC 回傳。"""
    local = (now or datetime.now(UTC)).astimezone(TAIPEI)
    start = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    following = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    return start.astimezone(UTC), following.astimezone(UTC)


async def app_figures(
    session: AsyncSession, current: CurrentUser, now: datetime | None = None
) -> AppFigures | None:
    try:
        visibility = await application_visibility(session, current)
    except AppError as exc:
        if exc.status_code == 403:  # 沒有任何應用權限碼：沒有可看的應用
            return None
        raise
    scope = select(Application.id)
    if visibility is not None:
        scope = scope.where(visibility)
    if await session.scalar(scope.limit(1)) is None:
        return None
    start, end = month_range(now)

    qa = (
        await session.execute(
            select(
                func.count().filter(QaRun.status == "passed"),
                func.count().filter(QaRun.status == "failed"),
            ).where(
                QaRun.application_id.in_(scope),
                QaRun.status.in_(("passed", "failed")),
                QaRun.completed_at >= start,
                QaRun.completed_at < end,
            )
        )
    ).one()
    passed, failed = qa
    rate: float | None = None
    if passed + failed > 0:
        rate = float(
            (Decimal(passed) * 100 / Decimal(passed + failed)).quantize(
                Decimal("0.1"), rounding=ROUND_HALF_UP
            )
        )

    deployed_rows = await session.execute(
        select(Deployment.environment, func.count())
        .where(
            Deployment.application_id.in_(scope),
            Deployment.status == "succeeded",
            Deployment.rollback_from.is_(None),
            Deployment.completed_at >= start,
            Deployment.completed_at < end,
        )
        .group_by(Deployment.environment)
    )
    deployed = {environment: count for environment, count in deployed_rows}
    rollbacks = (
        await session.execute(
            select(
                func.count().filter(Deployment.triggered_by == "auto_rollback"),
                func.count().filter(Deployment.triggered_by == "user"),
            ).where(
                Deployment.application_id.in_(scope),
                Deployment.rollback_from.is_not(None),
                Deployment.created_at >= start,
                Deployment.created_at < end,
            )
        )
    ).one()
    return AppFigures(
        qa_pass_rate_month=rate,
        deployments_month=DeploymentsMonth(
            test=deployed.get("test", 0), production=deployed.get("production", 0)
        ),
        rollbacks_month=RollbacksMonth(auto=rollbacks[0], manual=rollbacks[1]),
    )
