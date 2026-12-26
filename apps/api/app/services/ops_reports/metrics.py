"""維運報告的 metrics 彙整：數字全部來自查詢（incidents、remediation_actions、llm_calls、
backup_runs、agent_tasks、attachments、Prometheus），AI 不參與。

資料來源與定義（也會寫進報告的「資料來源與說明」）：
- 可用性：`service_unhealthy` 規則的異常（不含誤報）從 `first_seen` 到「來源恢復時間
  ／關閉時間／期間結束」的區間，與期間取交集後，所有服務的區間聯集即停機時間；
  可用性 ＝ 1 － 停機時間 ÷ 期間長度。這是估算（精度取決於告警偵測間隔），不是探測結果。
- 異常數：期間內建立（`first_seen`）的異常，依嚴重度。
- MTTR：上述異常中狀態為 resolved 者，`resolved_at － first_seen` 的平均。
- 自動修復比例：期間內建立、非誤報的異常中，至少有一次 Agent 觸發且驗證通過
  （succeeded）的修復動作者的比例；成功率：這些異常的 Agent 修復動作中，實際執行
  （succeeded／verification_failed／failed）者的成功比例（refused、precheck_failed 不計）。
- 誤報率：期間內建立的異常中標為 false_positive 的比例。
- Token 與成本：期間內的 `llm_calls`。
- 容量：資料庫大小（產生當下）、附件（累計到期間結束）、每日任務數（`agent_tasks` 建立日）、
  每月成本（最近 6 個月 `llm_calls`）、磁碟使用率（Prometheus，產生當下）。
- 備份：期間內結束的 `backup_runs`。
"""

from __future__ import annotations

import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    AgentTask,
    Attachment,
    BackupRun,
    Incident,
    LlmCall,
    OpsReport,
    RemediationAction,
)
from app.services.ops_clients import MonitoringUnavailableError, OpsClients
from app.services.ops_reports.periods import Period

SEVERITIES = ("critical", "high", "medium", "low")
EXECUTED_ACTION_STATUSES = ("succeeded", "verification_failed", "failed")
MONTHLY_COST_MONTHS = 6
DISK_QUERY = (
    '(1 - node_filesystem_avail_bytes{fstype!~"tmpfs|overlay|squashfs|ramfs"}'
    ' / node_filesystem_size_bytes{fstype!~"tmpfs|overlay|squashfs|ramfs"}) * 100'
)
METRICS_VERSION = 1


async def default_db_size(session: AsyncSession) -> int:
    value = await session.scalar(text("SELECT pg_database_size(current_database())"))
    return int(value or 0)


@dataclass
class ReportSources:
    """可替換的外部來源（測試給固定值）。"""

    db_size: Callable[[AsyncSession], Awaitable[int]] = default_db_size


def _pct(numerator: int, denominator: int) -> float | None:
    return None if denominator == 0 else round(numerator / denominator * 100, 1)


def _money(value: Any) -> float:
    return float(round(Decimal(value or 0), 4))


def _union_seconds(intervals: list[tuple[datetime, datetime]]) -> float:
    total = 0.0
    current: tuple[datetime, datetime] | None = None
    for start, end in sorted(intervals):
        if current is None or start > current[1]:
            if current is not None:
                total += (current[1] - current[0]).total_seconds()
            current = (start, end)
        else:
            current = (current[0], max(current[1], end))
    if current is not None:
        total += (current[1] - current[0]).total_seconds()
    return total


def _availability(incidents: list[Incident], period: Period) -> dict[str, Any]:
    by_target: dict[str, list[tuple[datetime, datetime]]] = {}
    for inc in incidents:
        if inc.rule_code != "service_unhealthy" or inc.status == "false_positive":
            continue
        end = inc.source_recovered_at or inc.resolved_at or period.end
        start, stop = max(inc.first_seen, period.start), min(end, period.end)
        if stop > start:
            by_target.setdefault(inc.target or "(unknown)", []).append((start, stop))
    everything = [i for items in by_target.values() for i in items]
    total = (period.end - period.start).total_seconds()
    downtime = _union_seconds(everything)
    return {
        "source": "incidents:service_unhealthy",
        "percent": round((1 - downtime / total) * 100, 3),
        "downtime_seconds": round(downtime),
        "outage_count": len(everything),
        "services": [
            {
                "service": target,
                "downtime_seconds": round(_union_seconds(items)),
                "outages": len(items),
            }
            for target, items in sorted(by_target.items())
        ],
    }


async def _incident_metrics(session: AsyncSession, period: Period) -> dict[str, Any]:
    rows = list(
        await session.scalars(
            select(Incident).where(Incident.first_seen < period.end).order_by(Incident.first_seen)
        )
    )
    created = [i for i in rows if i.first_seen >= period.start]
    # 可用性還要看更早建立、期間內仍未恢復的異常
    overlapping = [
        i
        for i in rows
        if i.first_seen < period.start
        and (i.source_recovered_at or i.resolved_at or period.end) > period.start
    ]
    by_severity = {s: 0 for s in SEVERITIES}
    by_status: dict[str, int] = {}
    for inc in created:
        by_severity[inc.severity] = by_severity.get(inc.severity, 0) + 1
        by_status[inc.status] = by_status.get(inc.status, 0) + 1
    resolved = [i for i in created if i.status == "resolved" and i.resolved_at is not None]
    durations = [(i.resolved_at - i.first_seen).total_seconds() for i in resolved if i.resolved_at]
    mttr = {
        "resolved_count": len(durations),
        "mean_seconds": round(sum(durations) / len(durations)) if durations else None,
        "max_seconds": round(max(durations)) if durations else None,
    }
    false_positive = by_status.get("false_positive", 0)
    cohort = [i for i in created if i.status != "false_positive"]
    cohort_ids = [i.id for i in cohort]
    actions: list[RemediationAction] = []
    if cohort_ids:
        actions = list(
            await session.scalars(
                select(RemediationAction).where(
                    RemediationAction.incident_id.in_(cohort_ids),
                    RemediationAction.triggered_by == "agent",
                )
            )
        )
    counts = {
        k: 0 for k in ("succeeded", "verification_failed", "failed", "refused", "precheck_failed")
    }
    for act in actions:
        if act.status in counts:
            counts[act.status] += 1
    executed = sum(counts[s] for s in EXECUTED_ACTION_STATUSES)
    auto_fixed = {a.incident_id for a in actions if a.status == "succeeded"}
    return {
        "availability": _availability(created + overlapping, period),
        "incidents": {
            "total": len(created),
            "by_severity": by_severity,
            "by_status": dict(sorted(by_status.items())),
        },
        "mttr": mttr,
        "remediation": {
            "incident_count": len(cohort),
            "auto_fixed_incidents": len(auto_fixed),
            "auto_fix_percent": _pct(len(auto_fixed), len(cohort)),
            "agent_actions": {"executed": executed, **counts},
            "success_percent": _pct(counts["succeeded"], executed),
        },
        "false_positive": {"count": false_positive, "percent": _pct(false_positive, len(created))},
    }


async def _llm_metrics(session: AsyncSession, period: Period) -> dict[str, Any]:
    window = (LlmCall.created_at >= period.start, LlmCall.created_at < period.end)
    calls, failed, tokens_in, tokens_out, cost, unpriced = (
        await session.execute(
            select(
                func.count(LlmCall.id),
                func.count(LlmCall.id).filter(LlmCall.status == "failed"),
                func.coalesce(func.sum(LlmCall.input_tokens), 0),
                func.coalesce(func.sum(LlmCall.output_tokens), 0),
                func.coalesce(func.sum(LlmCall.cost_twd), 0),
                func.count(LlmCall.id).filter(
                    LlmCall.cost_twd.is_(None), LlmCall.status == "succeeded"
                ),
            ).where(*window)
        )
    ).one()
    agent = func.coalesce(LlmCall.agent_code, "unknown")
    per_agent = (
        await session.execute(
            select(
                agent,
                func.count(LlmCall.id),
                func.coalesce(func.sum(LlmCall.input_tokens + LlmCall.output_tokens), 0),
                func.coalesce(func.sum(LlmCall.cost_twd), 0),
            )
            .where(*window)
            .group_by(agent)
            .order_by(func.coalesce(func.sum(LlmCall.cost_twd), 0).desc(), agent)
        )
    ).all()
    return {
        "calls": int(calls),
        "failed_calls": int(failed),
        "input_tokens": int(tokens_in),
        "output_tokens": int(tokens_out),
        "cost_twd": _money(cost),
        "unpriced_calls": int(unpriced),
        "by_agent": [
            {"agent_code": code, "calls": int(n), "tokens": int(tok), "cost_twd": _money(c)}
            for code, n, tok, c in per_agent
        ],
    }


def _month_starts(end_day: date, count: int) -> list[date]:
    first = end_day.replace(day=1)
    months = [first]
    for _ in range(count - 1):
        first = (first - timedelta(days=1)).replace(day=1)
        months.append(first)
    return list(reversed(months))


async def _capacity_metrics(
    session: AsyncSession,
    period: Period,
    tz: ZoneInfo,
    clients: OpsClients,
    sources: ReportSources,
) -> dict[str, Any]:
    db_size = await sources.db_size(session)
    previous = await session.scalar(
        select(OpsReport.metrics)
        .where(OpsReport.period_type == period.period_type, OpsReport.period_end <= period.start)
        .order_by(OpsReport.period_end.desc(), OpsReport.generated_at.desc())
        .limit(1)
    )
    previous_size = ((previous or {}).get("capacity") or {}).get("database_size_bytes")
    attach_total, attach_files = (
        await session.execute(
            select(
                func.coalesce(func.sum(Attachment.size_bytes), 0), func.count(Attachment.id)
            ).where(Attachment.created_at < period.end)
        )
    ).one()
    attach_added = await session.scalar(
        select(func.coalesce(func.sum(Attachment.size_bytes), 0)).where(
            Attachment.created_at >= period.start, Attachment.created_at < period.end
        )
    )

    local_day = func.date(func.timezone(tz.key, AgentTask.created_at))
    task_rows = {
        day: count
        for day, count in (
            await session.execute(
                select(local_day, func.count(AgentTask.id))
                .where(AgentTask.created_at >= period.start, AgentTask.created_at < period.end)
                .group_by(local_day)
            )
        ).all()
    }
    first_day = period.start.astimezone(tz).date()
    last_day = (period.end.astimezone(tz) - timedelta(seconds=1)).date()
    by_day: list[dict[str, Any]] = [
        {
            "date": (first_day + timedelta(days=n)).isoformat(),
            "count": int(task_rows.get(first_day + timedelta(days=n), 0)),
        }
        for n in range((last_day - first_day).days + 1)
    ]
    task_total = sum(d["count"] for d in by_day)
    peak = max(by_day, key=lambda d: (d["count"], d["date"]), default=None)

    months = _month_starts(last_day, MONTHLY_COST_MONTHS)
    range_start = datetime(months[0].year, months[0].month, 1, tzinfo=tz).astimezone(UTC)
    month_key = func.to_char(func.timezone(tz.key, LlmCall.created_at), "YYYY-MM")
    cost_rows = {
        key: (n, c)
        for key, n, c in (
            await session.execute(
                select(
                    month_key, func.count(LlmCall.id), func.coalesce(func.sum(LlmCall.cost_twd), 0)
                )
                .where(LlmCall.created_at >= range_start, LlmCall.created_at < period.end)
                .group_by(month_key)
            )
        ).all()
    }
    monthly_cost = [
        {
            "month": m.strftime("%Y-%m"),
            "calls": int(cost_rows.get(m.strftime("%Y-%m"), (0, 0))[0]),
            "cost_twd": _money(cost_rows.get(m.strftime("%Y-%m"), (0, 0))[1]),
        }
        for m in months
    ]

    disk: dict[str, Any] = {"source": "prometheus", "available": False, "volumes": []}
    try:
        samples = await clients.prometheus.query(DISK_QUERY)
    except MonitoringUnavailableError:
        samples = []
    else:
        disk["available"] = True
    volumes: list[dict[str, Any]] = [
        {
            "instance": s.labels.get("instance", ""),
            "mountpoint": s.labels.get("mountpoint", ""),
            "used_percent": round(s.value, 1),
        }
        for s in samples
        if not math.isnan(s.value)
    ]
    disk["volumes"] = sorted(volumes, key=lambda v: (v["instance"], v["mountpoint"]))
    disk["max_used_percent"] = max((v["used_percent"] for v in volumes), default=None)

    return {
        "database_size_bytes": db_size,
        "database_size_change_bytes": None
        if previous_size is None
        else db_size - int(previous_size),
        "attachments": {
            "files": int(attach_files),
            "total_bytes": int(attach_total),
            "added_bytes": int(attach_added or 0),
        },
        "disk": disk,
        "daily_tasks": {
            "total": task_total,
            "average_per_day": round(task_total / len(by_day), 1) if by_day else 0,
            "peak_date": peak["date"] if peak and peak["count"] else None,
            "peak_count": peak["count"] if peak else 0,
            "by_day": by_day,
        },
        "monthly_cost": monthly_cost,
    }


async def _backup_metrics(session: AsyncSession, period: Period) -> dict[str, Any]:
    runs = list(
        await session.scalars(
            select(BackupRun)
            .where(
                BackupRun.status.in_(("succeeded", "failed")),
                BackupRun.finished_at >= period.start,
                BackupRun.finished_at < period.end,
            )
            .order_by(BackupRun.finished_at)
        )
    )
    succeeded = [r for r in runs if r.status == "succeeded"]
    last = runs[-1] if runs else None
    last_ok = succeeded[-1] if succeeded else None
    return {
        "total": len(runs),
        "succeeded": len(succeeded),
        "failed": len(runs) - len(succeeded),
        "success_percent": _pct(len(succeeded), len(runs)),
        "last_status": last.status if last else None,
        "last_finished_at": last.finished_at.isoformat() if last and last.finished_at else None,
        "last_success_at": last_ok.finished_at.isoformat()
        if last_ok and last_ok.finished_at
        else None,
        "last_success_size_bytes": last_ok.size_bytes if last_ok else None,
    }


async def collect_metrics(
    session: AsyncSession,
    period: Period,
    tz: ZoneInfo,
    *,
    clients: OpsClients,
    sources: ReportSources | None = None,
) -> dict[str, Any]:
    metrics: dict[str, Any] = {
        "version": METRICS_VERSION,
        "period": {
            "start": period.start.isoformat(),
            "end": period.end.isoformat(),
            "timezone": tz.key,
            "seconds": int((period.end - period.start).total_seconds()),
        },
    }
    metrics.update(await _incident_metrics(session, period))
    metrics["llm"] = await _llm_metrics(session, period)
    metrics["capacity"] = await _capacity_metrics(
        session, period, tz, clients, sources or ReportSources()
    )
    metrics["backups"] = await _backup_metrics(session, period)
    return metrics
