"""簽核逾期提醒（P6-a2 #68）：目前這一關等待超過 `APPROVAL_OVERDUE_HOURS` 就發 `approval.overdue`。

runtime 的背景任務（`main.lifespan`）每 `APPROVAL_OVERDUE_SCAN_INTERVAL_SECONDS` 呼叫一次
`scan_overdue`，逐一檢查**測試與正式環境**已部署的應用（QA 環境不提醒）：

1. 在應用交易裡撈「單在簽核中、就是目前這一關、`pending`、`activated_at` 早於門檻、還沒提醒過」的
   步驟列（`FOR UPDATE OF s SKIP LOCKED`：多個 runtime 副本同時掃不會重複，也不會卡住正在核准的
   請求）。
2. 同一張單的這些列標上 `overdue_notified_at`，並在**同一個交易**寫一筆 `approval.overdue`
   （`app_events.emit`，平台 `event_outbox`）。所以同一關只提醒一次；核准人換到下一關會重新計時。
3. 單一應用出錯（schema 還沒升到 v3、資料庫錯誤）只記 log，不影響其他應用。

`current_approver_ids` 是這一關還沒簽、已逾期的核准人；`pending_since` 是輪到這一關的時間。
事件沒有觸發者（`actor_user_id` NULL）。
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from jb_one_dsl import ApplicationDsl, load_dsl
from jb_one_runtime import app_events
from jb_one_runtime.app_events import AppEvent, ApprovalRef, AppSource, RecordRef
from jb_one_runtime.approvals.tables import IN_PROGRESS, PENDING, instances_table, steps_table
from jb_one_runtime.cache import DslCache
from jb_one_runtime.contracts import ENVIRONMENTS, Environment
from jb_one_runtime.db import AppTarget, app_role_connection
from jb_one_runtime.logging import get_logger
from jb_one_runtime.records.tables import build_entity_table

logger = get_logger(__name__)

Clock = Callable[[], datetime]

_APPS_SQL: dict[Environment, Any] = {
    "test": sa.text(
        "SELECT a.id, a.code, a.name, a.test_version_id AS version_id FROM applications a "
        "WHERE a.test_version_id IS NOT NULL ORDER BY a.code"
    ),
    "production": sa.text(
        "SELECT a.id, a.code, a.name, a.current_version_id AS version_id FROM applications a "
        "WHERE a.current_version_id IS NOT NULL ORDER BY a.code"
    ),
}
_DSL_SQL = sa.text("SELECT dsl FROM app_versions WHERE id = :vid")
# schema 已升到 v3（有 overdue_notified_at）才掃；pg_attribute 不需要表的權限
_READY_SQL = sa.text(
    """
    SELECT EXISTS (
        SELECT 1 FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = :schema AND c.relname = 'approval_steps'
          AND a.attname = 'overdue_notified_at' AND NOT a.attisdropped
    )
    """
)


@dataclass
class OverdueReport:
    events: int = 0
    apps_scanned: int = 0
    unavailable_apps: list[str] = field(default_factory=list)


def _utcnow() -> datetime:
    return datetime.now(UTC)


async def _scan_app(
    engine: AsyncEngine,
    source: AppSource,
    *,
    now: datetime,
    cutoff: datetime,
    hours: float,
) -> int:
    target, dsl = source.target, source.dsl
    instances, steps = instances_table(target), steps_table(target)
    async with app_role_connection(engine, target) as conn:
        rows = [
            dict(row._mapping)
            for row in await conn.execute(
                sa.select(
                    steps.c.id,
                    steps.c.instance_id,
                    steps.c.step_code,
                    steps.c.approver_user_id,
                    steps.c.activated_at,
                    instances.c.entity,
                    instances.c.record_id,
                    instances.c.transition,
                    instances.c.requested_by,
                )
                .select_from(steps.join(instances, instances.c.id == steps.c.instance_id))
                .where(
                    steps.c.status == PENDING,
                    steps.c.seq == instances.c.current_step,
                    instances.c.status == IN_PROGRESS,
                    steps.c.overdue_notified_at.is_(None),
                    steps.c.activated_at.is_not(None),
                    steps.c.activated_at <= cutoff,
                )
                .order_by(steps.c.activated_at, steps.c.instance_id)
                .with_for_update(of=steps, skip_locked=True)
            )
        ]
        if not rows:
            return 0
        await conn.execute(
            sa.update(steps)
            .where(steps.c.id.in_([row["id"] for row in rows]))
            .values(overdue_notified_at=now)
        )
        grouped: dict[uuid.UUID, list[dict[str, Any]]] = {}
        for row in rows:
            grouped.setdefault(row["instance_id"], []).append(row)
        events: list[AppEvent] = []
        for instance_id, items in grouped.items():
            first = items[0]
            et = build_entity_table(dsl, target, first["entity"])
            if et is None:  # 實體已從 DSL 拿掉：標記但不發
                continue
            title_field = et.entity.title_field
            record_row = (
                await conn.execute(
                    sa.select(
                        et.col("state").label("state"),
                        (et.col(title_field) if title_field else sa.null()).label("title"),
                    ).where(et.col("id") == first["record_id"], et.col("deleted_at").is_(None))
                )
            ).first()
            if record_row is None:
                continue
            record = RecordRef(
                entity=et.entity,
                approval=et.approval,
                record_id=first["record_id"],
                title=record_row.title,
                applicant_id=first["requested_by"],
            )
            info = ApprovalRef(
                transition=first["transition"],
                from_state=record_row.state,
                to_state=record_row.state,
                instance_id=instance_id,
                step=first["step_code"],
                current_approver_ids={row["approver_user_id"] for row in items},
            )
            pending_since = min(row["activated_at"] for row in items)
            events.append(
                AppEvent(
                    app_events.APPROVAL_OVERDUE,
                    app_events.payload(
                        source,
                        record,
                        info,
                        pending_since=pending_since.astimezone(UTC).isoformat(),
                        overdue_hours=hours,
                    ),
                    now,
                    None,
                )
            )
        await app_events.emit(conn, source, events)
    return len(events)


async def scan_overdue(
    engine: AsyncEngine,
    dsl_cache: DslCache,
    *,
    overdue_hours: float,
    now: datetime | None = None,
    environments: tuple[Environment, ...] = ENVIRONMENTS,
) -> OverdueReport:
    """掃一輪（見模組說明）；`overdue_hours` 為 0 時什麼都不做。"""
    report = OverdueReport()
    if overdue_hours <= 0:
        return report
    moment = now or _utcnow()
    cutoff = moment - timedelta(hours=overdue_hours)
    for environment in environments:
        async with engine.connect() as conn:
            apps = list(await conn.execute(_APPS_SQL[environment]))
        for app in apps:
            label = f"{app.code}:{environment}"
            try:
                target = AppTarget(app.code, environment)
                dsl: ApplicationDsl | None = dsl_cache.get(app.version_id, environment)
                async with engine.connect() as conn:
                    if dsl is None:
                        dsl = load_dsl(await conn.scalar(_DSL_SQL, {"vid": app.version_id}))
                        dsl_cache.set(app.version_id, dsl, environment)
                    ready = bool(await conn.scalar(_READY_SQL, {"schema": target.schema}))
                if not dsl.approvals or not ready:
                    continue
                report.apps_scanned += 1
                source = AppSource(app.id, app.code, app.name, target, dsl)
                report.events += await _scan_app(
                    engine, source, now=moment, cutoff=cutoff, hours=overdue_hours
                )
            except (SQLAlchemyError, ValueError) as exc:
                logger.warning(
                    "approval_overdue_app_failed", app=label, error_type=type(exc).__name__
                )
                report.unavailable_apps.append(label)
    return report


async def run_overdue_loop(
    engine: AsyncEngine,
    dsl_cache: DslCache,
    *,
    overdue_hours: float,
    interval_seconds: float,
    stop: asyncio.Event,
    clock: Clock = _utcnow,
) -> None:
    """背景任務：每 `interval_seconds` 掃一次，直到 `stop`。任何例外只記 log，下一輪照跑。"""
    while not stop.is_set():
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), interval_seconds)
        if stop.is_set():
            break
        try:
            report = await scan_overdue(engine, dsl_cache, overdue_hours=overdue_hours, now=clock())
        except Exception:
            logger.exception("approval_overdue_round_crashed")
            continue
        if report.events or report.unavailable_apps:
            logger.info(
                "approval_overdue_round",
                events=report.events,
                apps_scanned=report.apps_scanned,
                unavailable_apps=report.unavailable_apps,
            )
