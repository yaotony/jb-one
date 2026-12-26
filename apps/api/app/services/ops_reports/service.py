"""產生維運報告：彙整 metrics → （可選）AI 摘要 → 模板渲染 → 寫入 `ops_reports`。

api（手動產生）與 ops-worker（排程）共用。報告的任何一段失敗都不會讓整份報告失敗：
AI 摘要失敗只是略過該段；Prometheus 查不到只讓磁碟使用率顯示「暫時無法取得」。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.ops_config import OpsConfig
from app.models import OpsReport
from app.services.ops_clients import OpsClients
from app.services.ops_reports.ai_summary import ai_summary_enabled, write_summary
from app.services.ops_reports.metrics import ReportSources, collect_metrics
from app.services.ops_reports.periods import Period, title_of
from app.services.ops_reports.render import render_markdown
from jb_one_llm import AIGateway


async def scheduled_report_exists(session: AsyncSession, period: Period) -> bool:
    found = await session.scalar(
        select(OpsReport.id).where(
            OpsReport.generated_by == "schedule",
            OpsReport.period_type == period.period_type,
            OpsReport.period_start == period.start,
        )
    )
    return found is not None


async def generate_report(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    period: Period,
    tz: ZoneInfo,
    generated_by: str,
    user_id: uuid.UUID | None,
    clients: OpsClients,
    gateway: AIGateway,
    config: OpsConfig,
    sources: ReportSources | None = None,
    ai_summary: bool = True,
    now: datetime | None = None,
) -> OpsReport | None:
    """產生並儲存一份報告。排程報告若該期間已有一份就回傳 None（不重複產生）。

    `ai_summary=False`（手動產生時要求不用 AI）與設定關閉都會略過 AI 段落。
    """
    moment = now or datetime.now(UTC)
    async with session_factory() as session:
        if generated_by == "schedule" and await scheduled_report_exists(session, period):
            return None
        metrics = await collect_metrics(session, period, tz, clients=clients, sources=sources)
        enabled = await ai_summary_enabled(session, config)

    summary: str | None = None
    if not enabled:
        metrics["ai_summary"] = {"status": "disabled", "reason": "設定已關閉 AI 摘要"}
    elif not ai_summary:
        metrics["ai_summary"] = {"status": "disabled", "reason": "這次產生時要求不使用 AI 摘要"}
    else:
        summary, metrics["ai_summary"] = await write_summary(gateway, metrics, user_id=user_id)

    title = title_of(period, tz)
    content = render_markdown(
        title=title,
        metrics=metrics,
        tz=tz,
        generated_at=moment,
        generated_by=generated_by,
        ai_summary=summary,
    )
    report = OpsReport(
        period_type=period.period_type,
        period_start=period.start,
        period_end=period.end,
        title=title,
        content=content,
        metrics=metrics,
        generated_at=moment,
        generated_by=generated_by,
        generated_by_user_id=user_id,
    )
    async with session_factory() as session:
        session.add(report)
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            if generated_by == "schedule":  # 另一個程序剛產生同一期間
                return None
            raise
        await session.refresh(report)
    return report
