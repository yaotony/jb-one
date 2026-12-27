"""異常的嚴重度通知路由與 Teams／Email 寄送（P7-h #60）。

- `PUT /ops/settings` 的 `observation`、`notification_routing`：讀寫、驗證連線類型、稽核。
- 異常建立：依路由送平台內通知、寫 `incident_notifications`（Teams／Email 待寄）；
  預設 critical／high 三個管道、medium／low 只有平台內；路由空的嚴重度不通知。
- ops-worker 寄出（`incident_delivery.deliver_pending`）：成功、失敗重試到上限、沒有金鑰、連線刪除。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import delete, insert, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.config import IntegrationsSettings, NotificationSettings
from app.core.database import create_engine, create_session_factory
from app.core.permissions import IT_ADMIN
from app.models import (
    AuditLog,
    ExternalConnection,
    IncidentEvent,
    IncidentNotification,
    Notification,
    NotificationDelivery,
    OpsSetting,
)
from app.services.incident_delivery import MAX_ATTEMPTS, deliver_pending
from app.services.incidents import IncidentSignal, report_incident
from app.services.integration_crypto import build_cipher
from app.services.integration_probe import ConnectionProber
from tests.conftest import TEST_INTEGRATIONS_KEY, ClientFactory, create_user
from tests.incident_helpers import ops_configure, reset_ops, unique_target
from tests.integration_helpers import RecordingTransport, fake_resolver
from tests.notification_helpers import SendingSmtpFactory, message_text
from tests.project_helpers import sign_in

pytestmark = pytest.mark.integration

SETTINGS = "/api/v1/ops/settings"


async def _execute(db: str, *statements: Any) -> None:
    engine = create_async_engine(db)
    try:
        async with engine.begin() as conn:
            for statement in statements:
                await conn.execute(statement)
    finally:
        await engine.dispose()


async def _scalars(db: str, statement: Any) -> list[Any]:
    engine = create_async_engine(db)
    try:
        async with AsyncSession(engine) as session:
            return list((await session.scalars(statement)).all())
    finally:
        await engine.dispose()


@pytest.fixture
async def db(migrated_database: str) -> AsyncIterator[str]:
    await reset_ops(migrated_database)
    await _execute(migrated_database, delete(IncidentNotification), delete(OpsSetting))
    yield migrated_database
    await _execute(migrated_database, delete(IncidentNotification), delete(OpsSetting))


def _cipher() -> Any:
    cipher = build_cipher(IntegrationsSettings(integrations_encryption_key=TEST_INTEGRATIONS_KEY))
    assert cipher is not None
    return cipher


async def _connection(db: str, kind: str) -> uuid.UUID:
    connection_id = uuid.uuid4()
    if kind == "smtp":
        config: dict[str, Any] = {
            "host": "smtp.example.com",
            "port": 465,
            "security": "ssl",
            "from_address": "ops@example.com",
        }
        secret = None
    else:
        config = {"channel_label": "維運"}
        secret = "https://contoso.webhook.office.com/webhookb2/ops-hook"
    await _execute(
        db,
        insert(ExternalConnection).values(
            id=connection_id,
            name=f"ops-{connection_id.hex[:10]}",
            type=kind,
            config=config,
            encrypted_credentials=None
            if secret is None
            else _cipher().encrypt({"secret": secret}, connection_id=connection_id),
        ),
    )
    return connection_id


async def _route(db: str, value: dict[str, Any]) -> None:
    await _execute(
        db,
        delete(OpsSetting).where(OpsSetting.key == "notification_routing"),
        insert(OpsSetting).values(key="notification_routing", value=value),
    )


async def _report(db: str, severity: str, target: str) -> uuid.UUID:
    engine = create_engine(db)
    try:
        factory = create_session_factory(engine)
        async with factory() as session:
            outcome = await report_incident(
                session,
                IncidentSignal(
                    rule_code="test_rule",
                    target=target,
                    title="路由測試",
                    summary="某個服務掛了",
                    severity=severity,
                ),
            )
            assert outcome.incident is not None
            incident_id = outcome.incident.id
            await session.commit()
            return incident_id
    finally:
        await engine.dispose()


# ---- 維運設定 API ----


async def test_settings_read_and_update_observation_and_routing(
    db: str, make_auth_client: ClientFactory
) -> None:
    teams = await _connection(db, "teams_webhook")
    smtp = await _connection(db, "smtp")
    async with make_auth_client(configure=ops_configure()) as client:
        admin = await create_user(db, roles=(IT_ADMIN,))
        actor = await sign_in(client, admin)
        initial = (await actor.get(SETTINGS)).json()["data"]
        assert initial["observation"] == {"minutes": 10, "failure_threshold": 3}
        assert initial["notification_routing"] == {
            "severities": {
                "critical": ["in_app", "teams", "email"],
                "high": ["in_app", "teams", "email"],
                "medium": ["in_app"],
                "low": ["in_app"],
            },
            "teams_connection_id": None,
            "email_connection_id": None,
        }

        response = await actor.put(SETTINGS, {"observation": {"minutes": 15}})
        assert response.status_code == 200, response.text
        assert response.json()["data"]["observation"] == {"minutes": 15, "failure_threshold": 3}

        # 連線類型不對 → 422（Teams 給了 smtp 連線）
        wrong = await actor.put(
            SETTINGS, {"notification_routing": {"teams_connection_id": str(smtp)}}
        )
        assert wrong.status_code == 422, wrong.text
        detail = wrong.json()["error"]["details"][0]
        assert detail["loc"] == ["body", "notification_routing", "teams_connection_id"]
        assert "teams_webhook" in detail["msg"]
        missing = await actor.put(
            SETTINGS, {"notification_routing": {"email_connection_id": str(uuid.uuid4())}}
        )
        assert missing.status_code == 422
        invalid: list[dict[str, Any]] = [
            {"observation": {"minutes": 1441}},
            {"observation": {"failure_threshold": 0}},
            {"notification_routing": {"severities": {"critical": ["sms"]}}},
            {"notification_routing": {"severities": {"urgent": ["in_app"]}}},
            {"observation": {}},
        ]
        for body in invalid:
            assert (await actor.put(SETTINGS, body)).status_code == 422, body

        ok = await actor.put(
            SETTINGS,
            {
                "notification_routing": {
                    "severities": {"medium": ["in_app", "email"], "low": []},
                    "teams_connection_id": str(teams),
                    "email_connection_id": str(smtp),
                }
            },
        )
        assert ok.status_code == 200, ok.text
        routing = ok.json()["data"]["notification_routing"]
        assert routing["severities"]["medium"] == ["in_app", "email"]
        assert routing["severities"]["low"] == []
        assert routing["severities"]["critical"] == ["in_app", "teams", "email"]
        assert routing["teams_connection_id"] == str(teams)
        # 取消指定連線
        cleared = await actor.put(SETTINGS, {"notification_routing": {"teams_connection_id": None}})
        assert cleared.json()["data"]["notification_routing"]["teams_connection_id"] is None
    audits = await _scalars(
        db,
        select(AuditLog)
        .where(AuditLog.action == "ops.settings.updated", AuditLog.user_id == admin.id)
        .order_by(AuditLog.created_at),
    )
    fields = [{c["field"] for c in a.details["changes"]} for a in audits]
    assert fields[0] == {"observation.minutes"}
    assert fields[1] == {
        "notification_routing.severities.medium",
        "notification_routing.severities.low",
        "notification_routing.teams_connection_id",
        "notification_routing.email_connection_id",
    }
    assert fields[2] == {"notification_routing.teams_connection_id"}


# ---- 異常建立時的路由 ----


async def test_critical_incident_queues_teams_and_email(db: str) -> None:
    admin = await create_user(db, roles=(IT_ADMIN,))
    teams = await _connection(db, "teams_webhook")
    smtp = await _connection(db, "smtp")
    await _route(db, {"teams_connection_id": str(teams), "email_connection_id": str(smtp)})
    incident_id = await _report(db, "critical", unique_target("crit"))
    rows = await _scalars(
        db, select(IncidentNotification).where(IncidentNotification.incident_id == incident_id)
    )
    assert sorted(row.channel for row in rows) == ["email", "teams"]
    assert all(row.status == "pending" and row.kind == "created" for row in rows)
    assert {row.connection_id for row in rows} == {teams, smtp}
    in_app = await _scalars(
        db, select(Notification).where(Notification.resource_id == str(incident_id))
    )
    assert admin.id in {n.user_id for n in in_app}
    [notified] = await _scalars(
        db,
        select(IncidentEvent).where(
            IncidentEvent.incident_id == incident_id,
            IncidentEvent.payload["kind"].astext == "notified",
        ),
    )
    assert notified.payload["channels"] == ["in_app", "teams", "email"]


async def test_medium_is_in_app_only_and_empty_route_skips(db: str) -> None:
    await create_user(db, roles=(IT_ADMIN,))
    teams = await _connection(db, "teams_webhook")
    await _route(
        db,
        {"teams_connection_id": str(teams), "severities": {"low": []}},
    )
    medium = await _report(db, "medium", unique_target("med"))
    assert (
        await _scalars(
            db, select(IncidentNotification).where(IncidentNotification.incident_id == medium)
        )
        == []
    )
    assert await _scalars(db, select(Notification).where(Notification.resource_id == str(medium)))
    low = await _report(db, "low", unique_target("low"))
    assert (
        await _scalars(db, select(Notification).where(Notification.resource_id == str(low))) == []
    )
    events = await _scalars(
        db,
        select(IncidentEvent).where(
            IncidentEvent.incident_id == low,
            IncidentEvent.payload["kind"].astext == "notified",
        ),
    )
    assert events == []


async def test_deleted_connection_does_not_break_incidents(db: str) -> None:
    """路由指定的連線之後被刪除：異常照常建立、平台內通知照送，只是不排入那個管道。"""
    admin = await create_user(db, roles=(IT_ADMIN,))
    teams = await _connection(db, "teams_webhook")
    smtp = await _connection(db, "smtp")
    await _route(db, {"teams_connection_id": str(teams), "email_connection_id": str(smtp)})
    await _execute(db, delete(ExternalConnection).where(ExternalConnection.id == teams))
    incident_id = await _report(db, "critical", unique_target("gone"))
    rows = await _scalars(
        db, select(IncidentNotification).where(IncidentNotification.incident_id == incident_id)
    )
    assert [row.channel for row in rows] == ["email"]
    in_app = await _scalars(
        db, select(Notification).where(Notification.resource_id == str(incident_id))
    )
    assert admin.id in {n.user_id for n in in_app}


async def test_external_channel_without_connection_is_not_queued(db: str) -> None:
    await create_user(db, roles=(IT_ADMIN,))
    incident_id = await _report(db, "high", unique_target("noconn"))
    assert (
        await _scalars(
            db, select(IncidentNotification).where(IncidentNotification.incident_id == incident_id)
        )
        == []
    )


# ---- ops-worker 寄出 ----


def _prober(smtp: SendingSmtpFactory, teams: RecordingTransport) -> ConnectionProber:
    return ConnectionProber(
        IntegrationsSettings(),
        resolver=fake_resolver(),
        smtp_factory=smtp,
        smtp_ssl_factory=smtp,
        http_transport=teams,
    )


async def _deliver(
    db: str, smtp: SendingSmtpFactory, teams: RecordingTransport, *, cipher: Any
) -> Any:
    engine = create_engine(db)
    try:
        return await deliver_pending(
            create_session_factory(engine),
            NotificationSettings(),
            cipher,
            _prober(smtp, teams),
            link_base="https://jb-one.example.com",
        )
    finally:
        await engine.dispose()


async def test_deliver_sends_email_and_teams(db: str) -> None:
    admin = await create_user(db, roles=(IT_ADMIN,))
    teams_id = await _connection(db, "teams_webhook")
    smtp_id = await _connection(db, "smtp")
    await _route(db, {"teams_connection_id": str(teams_id), "email_connection_id": str(smtp_id)})
    incident_id = await _report(db, "critical", unique_target("send"))
    smtp = SendingSmtpFactory()
    teams = RecordingTransport(lambda request: httpx.Response(200))
    report = await _deliver(db, smtp, teams, cipher=_cipher())
    assert report.sent >= 2
    rows = await _scalars(
        db, select(IncidentNotification).where(IncidentNotification.incident_id == incident_id)
    )
    assert {row.status for row in rows} == {"sent"} and all(row.sent_at for row in rows)
    assert admin.email in {message["To"] for message in smtp.messages}
    body = message_text(smtp.messages[0])
    assert "路由測試" in body and f"/ops/incidents/{incident_id}" in body
    assert teams.requests and teams.requests[0].url.host == "contoso.webhook.office.com"
    deliveries = await _scalars(
        db, select(NotificationDelivery).where(NotificationDelivery.connection_id == smtp_id)
    )
    assert deliveries and all(d.status == "sent" for d in deliveries)


async def test_deliver_retries_then_fails(db: str) -> None:
    await create_user(db, roles=(IT_ADMIN,))
    teams_id = await _connection(db, "teams_webhook")
    await _route(db, {"teams_connection_id": str(teams_id)})
    incident_id = await _report(db, "high", unique_target("retry"))
    teams = RecordingTransport(lambda request: httpx.Response(500))
    for attempt in range(1, MAX_ATTEMPTS + 1):
        await _deliver(db, SendingSmtpFactory(), teams, cipher=_cipher())
        [row] = await _scalars(
            db, select(IncidentNotification).where(IncidentNotification.incident_id == incident_id)
        )
        assert row.attempts == attempt
        expected = "failed" if attempt == MAX_ATTEMPTS else "pending"
        assert row.status == expected and "HTTP 500" in (row.last_error or "")
    assert len(teams.requests) == MAX_ATTEMPTS


async def test_deliver_without_key_or_connection(db: str) -> None:
    await create_user(db, roles=(IT_ADMIN,))
    teams_id = await _connection(db, "teams_webhook")
    await _route(db, {"teams_connection_id": str(teams_id)})
    no_key = await _report(db, "high", unique_target("nokey"))
    await _deliver(
        db, SendingSmtpFactory(), RecordingTransport(lambda r: httpx.Response(200)), cipher=None
    )
    [row] = await _scalars(
        db, select(IncidentNotification).where(IncidentNotification.incident_id == no_key)
    )
    assert row.status == "failed" and "INTEGRATIONS_ENCRYPTION_KEY" in (row.last_error or "")

    deleted = await _report(db, "high", unique_target("deleted"))
    await _execute(db, delete(ExternalConnection).where(ExternalConnection.id == teams_id))
    await _deliver(
        db,
        SendingSmtpFactory(),
        RecordingTransport(lambda r: httpx.Response(200)),
        cipher=_cipher(),
    )
    [row] = await _scalars(
        db, select(IncidentNotification).where(IncidentNotification.incident_id == deleted)
    )
    assert row.status == "skipped" and row.connection_id is None
