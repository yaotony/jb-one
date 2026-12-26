"""異常紀錄測試的共用輔助（#48）。

- `ops_configure(...)`：app 建立後換成測試用的 webhook 密鑰、假的 Prometheus／Alertmanager／
  備份狀態（`app.services.ops_testing`）、不排 Celery 的規則同步，並把 SSE 補抓間隔調短。
- `reset_ops(database_url)`：清空異常、事件、通知，告警規則回到預設值（每個測試前呼叫，
  避免別的測試留下的未關閉異常被合併進來）。
- `alert(...)`：組一則 Alertmanager webhook 告警；`post_alerts(...)`：帶密鑰送出。
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import FastAPI
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.ops_config import OpsConfig
from app.models import AlertRule, Incident, IncidentEvent, Notification
from app.services.alert_rule_catalog import RULES
from app.services.alert_rules import stored_thresholds
from app.services.ops_clients import OpsClients
from app.services.ops_testing import fake_ops_clients

WEBHOOK = "/api/v1/ops/alerts/webhook"
INCIDENTS = "/api/v1/ops/incidents"
RULES_PATH = "/api/v1/ops/alert-rules"
SILENCES = "/api/v1/ops/silences"
OVERVIEW = "/api/v1/ops/overview"
OPS_TICKET = "/api/v1/ops/events/ticket"
NOTIFICATIONS = "/api/v1/notifications"
WEBHOOK_TOKEN = "test-webhook-token-0123456789"
GRAFANA_URL = "http://grafana.test"


def ops_configure(
    holder: list[FastAPI] | None = None,
    *,
    token: str | None = WEBHOOK_TOKEN,
    clients: OpsClients | None = None,
    enqueue: Callable[[], None] | None = None,
) -> Callable[[FastAPI], None]:
    def configure(app: FastAPI) -> None:
        app.state.ops_config = OpsConfig(ops_alert_webhook_token=token, ops_grafana_url=GRAFANA_URL)
        app.state.ops_clients = clients or fake_ops_clients()
        app.state.enqueue_rules_sync = enqueue or (lambda: None)
        app.state.incident_stream_poll_seconds = 0.3
        if holder is not None:
            holder.append(app)

    return configure


async def reset_ops(database_url: str) -> None:
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(delete(IncidentEvent))
            await conn.execute(delete(Incident))
            await conn.execute(delete(Notification))
            for rule in RULES:
                await conn.execute(
                    update(AlertRule)
                    .where(AlertRule.code == rule.code)
                    .values(
                        enabled=True,
                        thresholds=stored_thresholds(rule.default_thresholds()),
                        severity=rule.severity,
                        silence_windows=[],
                    )
                )
    finally:
        await engine.dispose()


def alert(
    rule_code: str = "api_5xx_ratio",
    *,
    target: str | None = None,
    status: str = "firing",
    starts_at: datetime | None = None,
    ends_at: datetime | None = None,
    severity: str | None = None,
    labels: dict[str, str] | None = None,
    annotations: dict[str, str] | None = None,
    use_alertname_only: bool = False,
) -> dict[str, Any]:
    values: dict[str, str] = {"alertname": rule_code}
    if not use_alertname_only:
        values["rule_code"] = rule_code
    if target is not None:
        values["target"] = target
    if severity is not None:
        values["severity"] = severity
    values.update(labels or {})
    body: dict[str, Any] = {
        "status": status,
        "labels": values,
        "annotations": annotations or {"summary": f"{rule_code} 觸發", "description": "測試告警"},
        "startsAt": (starts_at or datetime(2026, 12, 25, 1, 0, tzinfo=UTC)).isoformat(),
        "endsAt": (ends_at.isoformat() if ends_at else "0001-01-01T00:00:00Z"),
        "generatorURL": "http://prometheus:9090/graph",
        "fingerprint": uuid.uuid4().hex[:16],
    }
    return body


async def post_alerts(
    client: httpx.AsyncClient, *alerts: dict[str, Any], token: str | None = WEBHOOK_TOKEN
) -> httpx.Response:
    headers = {} if token is None else {"Authorization": f"Bearer {token}"}
    payload = {
        "version": "4",
        "status": "firing",
        "receiver": "jb-one-platform",
        "groupKey": "{}",
        "alerts": list(alerts),
    }
    return await client.post(WEBHOOK, json=payload, headers=headers)


async def incidents_by_target(database_url: str, target: str) -> list[Incident]:
    engine = create_async_engine(database_url)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            rows = await session.scalars(
                select(Incident).where(Incident.target == target).order_by(Incident.created_at)
            )
            return list(rows)
    finally:
        await engine.dispose()


async def events_of(database_url: str, incident_id: uuid.UUID) -> list[IncidentEvent]:
    engine = create_async_engine(database_url)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            rows = await session.scalars(
                select(IncidentEvent)
                .where(IncidentEvent.incident_id == incident_id)
                .order_by(IncidentEvent.id)
            )
            return list(rows)
    finally:
        await engine.dispose()


async def notifications_of(database_url: str, user_id: uuid.UUID) -> list[Notification]:
    engine = create_async_engine(database_url)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            rows = await session.scalars(
                select(Notification)
                .where(Notification.user_id == user_id)
                .order_by(Notification.created_at)
            )
            return list(rows)
    finally:
        await engine.dispose()


def unique_target(label: str = "t") -> str:
    return f"{label}-{uuid.uuid4().hex[:10]}"
