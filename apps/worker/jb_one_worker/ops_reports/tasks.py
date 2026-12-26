"""維運報告的 Celery 任務（佇列 `ops`）。

- `generate_weekly_report`／`generate_monthly_report`：beat 呼叫，產生上一個完整的週／月；
  該期間已有排程報告就略過（beat 重送、ops-worker 重啟都不會重複）。
- 回傳 generated／skipped（已存在）。AI 摘要失敗不會讓任務失敗（只是少了那一段）。

測試用 `override_ops_reports(clients=…, config=…, sources=…, now=…)` 換掉外部來源與現在時間。
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from app.core.backup_config import load_backup_config
from app.core.ops_config import OpsConfig, load_ops_config
from app.services.ops_clients import OpsClients, build_ops_clients
from app.services.ops_reports.metrics import ReportSources
from app.services.ops_reports.periods import Period, previous_month, previous_week
from app.services.ops_reports.service import generate_report
from jb_one_worker._async import run_sync
from jb_one_worker.celery_app import celery_app
from jb_one_worker.ops_reports.schedule import MONTHLY_REPORT, WEEKLY_REPORT
from jb_one_worker.runtime import open_resources


@dataclass
class _Overrides:
    clients: OpsClients | None = None
    config: OpsConfig | None = None
    sources: ReportSources | None = None
    now: datetime | None = None


_overrides = _Overrides()


@contextmanager
def override_ops_reports(
    *,
    clients: OpsClients | None = None,
    config: OpsConfig | None = None,
    sources: ReportSources | None = None,
    now: datetime | None = None,
) -> Iterator[None]:
    global _overrides
    previous = _overrides
    _overrides = _Overrides(clients, config, sources, now)
    try:
        yield
    finally:
        _overrides = previous


async def _generate(kind: str) -> str:
    config = _overrides.config or load_ops_config()
    tz = ZoneInfo(load_backup_config().backup_timezone)
    now = _overrides.now or datetime.now(UTC)
    period: Period = previous_week(now, tz) if kind == "weekly" else previous_month(now, tz)
    async with open_resources() as resources:
        report = await generate_report(
            resources.session_factory,
            period=period,
            tz=tz,
            generated_by="schedule",
            user_id=None,
            clients=_overrides.clients or build_ops_clients(config),
            gateway=resources.gateway,
            config=config,
            sources=_overrides.sources,
            now=now,
        )
    return "skipped" if report is None else "generated"


@celery_app.task(name=WEEKLY_REPORT)
def generate_weekly_report() -> str:
    return run_sync(_generate("weekly"))


@celery_app.task(name=MONTHLY_REPORT)
def generate_monthly_report() -> str:
    return run_sync(_generate("monthly"))
