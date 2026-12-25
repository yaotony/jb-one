"""系統監控頁的彙總（`GET /ops/overview`，#48；母單 #43 User Story 46）。

資料來源與降級：
- 服務健康、24 小時 5xx 比例與 P95、磁碟：查 Prometheus。查不到時這些欄位是空值／空清單，
  `prometheus.available=false`，其餘照常回傳（監控元件停掉不影響這個 API）。
- 觸發中的告警數：查 Alertmanager，查不到時 `active_alerts=null`。
- 平台依賴（database、redis）：api 自己檢查（與 `/health/ready` 相同），不經 Prometheus。
- 佇列長度：直接讀 Redis（Celery 佇列 agents、ops）。
- AI Gateway：熔斷狀態（Redis）。
- 最近一次備份：`BackupStatusSource`（`backup_runs`）。
- 未關閉的異常數：`incidents`。
"""

from __future__ import annotations

import asyncio
import math
from collections import defaultdict
from collections.abc import Awaitable
from datetime import UTC, datetime

from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ops_config import OpsConfig
from app.models import Incident
from app.schemas.incidents import (
    BackupSummary,
    DependencyHealth,
    DiskUsage,
    GatewayStatus,
    HttpSummary,
    IncidentCounts,
    MonitoringSource,
    OpsOverview,
    OverviewLinks,
    QueueStatus,
    ServiceHealth,
)
from app.services.health import check_dependencies
from app.services.incidents import OPEN_STATUSES
from app.services.ops_clients import MetricSample, MonitoringUnavailableError, OpsClients
from jb_one_llm import AIGateway

_FS = 'fstype!~"tmpfs|overlay|squashfs|ramfs"'
_ROUTE_FILTER = 'route!~"/metrics|.*/events.*"'
SERVICES_QUERY = 'up{job=~".+"}'
REQUESTS_QUERY = "sum(increase(jb_one_http_requests_total[24h]))"
ERROR_RATIO_QUERY = (
    'sum(increase(jb_one_http_requests_total{status=~"5.."}[24h]))'
    " / clamp_min(sum(increase(jb_one_http_requests_total[24h])), 1) * 100"
)
P95_QUERY = (
    "histogram_quantile(0.95, sum by (le) (increase("
    f"jb_one_http_request_duration_seconds_bucket{{{_ROUTE_FILTER}}}[24h]))) * 1000"
)
DISK_QUERY = (
    f"(1 - node_filesystem_avail_bytes{{{_FS}}} / node_filesystem_size_bytes{{{_FS}}}) * 100"
)
QUEUES = ("agents", "ops")


def _number(samples: list[MetricSample]) -> float | None:
    if not samples or math.isnan(samples[0].value) or math.isinf(samples[0].value):
        return None
    return round(samples[0].value, 3)


def services_from(samples: list[MetricSample]) -> list[ServiceHealth]:
    counts: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for sample in samples:
        job = sample.labels.get("job") or "unknown"
        counts[job][1] += 1
        if sample.value >= 1:
            counts[job][0] += 1
    result: list[ServiceHealth] = []
    for job, (up, total) in sorted(counts.items()):
        status = "up" if up == total else ("down" if up == 0 else "degraded")
        result.append(
            ServiceHealth(name=job, status=status, instances_up=up, instances_total=total)
        )
    return result


def disks_from(samples: list[MetricSample]) -> list[DiskUsage]:
    return [
        DiskUsage(
            instance=s.labels.get("instance", ""),
            mountpoint=s.labels.get("mountpoint", ""),
            usage_percent=round(s.value, 1),
        )
        for s in sorted(
            samples, key=lambda s: (s.labels.get("instance", ""), s.labels.get("mountpoint", ""))
        )
        if not math.isnan(s.value)
    ]


async def _try[T](awaitable: Awaitable[T]) -> T | MonitoringUnavailableError:
    try:
        return await awaitable
    except MonitoringUnavailableError as exc:
        return exc


async def _queue_lengths(app: FastAPI) -> list[QueueStatus]:
    from app.api.metrics import queue_keys

    client = app.state.redis.client
    result: list[QueueStatus] = []
    for queue in QUEUES:
        try:
            total = 0
            for key in queue_keys(queue):
                total += int(await client.llen(key))
            result.append(QueueStatus(name=queue, length=total))
        except Exception:
            result.append(QueueStatus(name=queue, length=None))
    return result


async def _gateway(app: FastAPI) -> list[GatewayStatus]:
    gateway: AIGateway = app.state.ai_gateway
    try:
        statuses = await gateway.provider_statuses()
    except Exception:
        return []
    return [
        GatewayStatus(
            provider=s.name,
            configured=s.configured,
            circuit_open=s.circuit_open_seconds > 0,
            circuit_open_seconds=s.circuit_open_seconds,
        )
        for s in statuses
        if s.implemented
    ]


async def incident_counts(session: AsyncSession) -> IncidentCounts:
    rows = await session.execute(
        select(Incident.severity, func.count())
        .where(Incident.status.in_(OPEN_STATUSES))
        .group_by(Incident.severity)
    )
    by_severity = {"critical": 0, "high": 0, "medium": 0, "low": 0}
    for severity, count in rows.all():
        by_severity[severity] = int(count)
    return IncidentCounts(open_total=sum(by_severity.values()), by_severity=by_severity)


async def build_overview(
    app: FastAPI, session: AsyncSession, clients: OpsClients, config: OpsConfig
) -> OpsOverview:
    prom = clients.prometheus
    services, requests, ratio, p95, disks, alerts = await asyncio.gather(
        _try(prom.query(SERVICES_QUERY)),
        _try(prom.query(REQUESTS_QUERY)),
        _try(prom.query(ERROR_RATIO_QUERY)),
        _try(prom.query(P95_QUERY)),
        _try(prom.query(DISK_QUERY)),
        _try(clients.alertmanager.active_alerts()),
    )
    prom_results = (services, requests, ratio, p95, disks)
    prom_error = next((r for r in prom_results if isinstance(r, MonitoringUnavailableError)), None)

    def ok(value: list[MetricSample] | MonitoringUnavailableError) -> list[MetricSample]:
        return [] if isinstance(value, MonitoringUnavailableError) else value

    settings = app.state.settings
    checks = await check_dependencies(
        app.state.db_engine, app.state.redis, settings.health_check_timeout_seconds
    )
    backup = await clients.backups.latest(session)
    return OpsOverview(
        generated_at=datetime.now(UTC),
        prometheus=MonitoringSource(
            available=prom_error is None, error=None if prom_error is None else str(prom_error)
        ),
        alertmanager=MonitoringSource(
            available=not isinstance(alerts, MonitoringUnavailableError),
            error=str(alerts) if isinstance(alerts, MonitoringUnavailableError) else None,
        ),
        active_alerts=None if isinstance(alerts, MonitoringUnavailableError) else len(alerts),
        services=services_from(ok(services)),
        dependencies=[
            DependencyHealth(name=c.name, status=c.status, latency_ms=c.latency_ms) for c in checks
        ],
        http=HttpSummary(
            requests_24h=_number(ok(requests)),
            error_ratio_24h=_number(ok(ratio)),
            p95_ms_24h=_number(ok(p95)),
        ),
        queues=await _queue_lengths(app),
        ai_gateway=await _gateway(app),
        disks=disks_from(ok(disks)),
        last_backup=None
        if backup is None
        else BackupSummary(
            id=backup.id,
            kind=backup.kind,
            status=backup.status,
            started_at=backup.started_at,
            finished_at=backup.finished_at,
            size_bytes=backup.size_bytes,
            error=backup.error,
        ),
        incidents=await incident_counts(session),
        links=OverviewLinks(grafana=config.ops_grafana_url),
    )
