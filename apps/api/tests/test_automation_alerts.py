"""投遞連續失敗告警接上 Email／Teams（#63）。

剛觸發告警時寄一次，寄給具 automation.manage 的人。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import insert, select

from app.core.config import IntegrationsSettings, NotificationSettings
from app.core.permissions import GENERAL_USER, IT_ADMIN
from app.models import ExternalConnection, NotificationDelivery
from app.services.automation_alerts import AutomationAlerter, automation_managers
from app.services.integration_crypto import build_cipher
from app.services.integration_probe import ConnectionProber
from tests.conftest import TEST_INTEGRATIONS_KEY, create_user
from tests.integration_helpers import RecordingTransport, fake_resolver
from tests.notification_helpers import SendingSmtpFactory, message_text
from tests.outbox_helpers import OutboxWorld, outbox_world

pytestmark = pytest.mark.integration


@pytest.fixture
async def world(migrated_database: str) -> AsyncIterator[OutboxWorld]:
    async with outbox_world(migrated_database) as built:
        yield built


def _cipher() -> Any:
    cipher = build_cipher(IntegrationsSettings(integrations_encryption_key=TEST_INTEGRATIONS_KEY))
    assert cipher is not None
    return cipher


async def _connection(world: OutboxWorld, kind: str) -> uuid.UUID:
    connection_id = uuid.uuid4()
    config: dict[str, Any]
    if kind == "smtp":
        config = {
            "host": "smtp.example.com",
            "port": 465,
            "security": "ssl",
            "from_address": "alert@example.com",
        }
        secret = None
    else:
        config = {"channel_label": "維運"}
        secret = "https://contoso.webhook.office.com/webhookb2/alert-hook"
    async with world.factory() as session:
        await session.execute(
            insert(ExternalConnection).values(
                id=connection_id,
                name=f"alert-{connection_id.hex[:10]}",
                type=kind,
                config=config,
                encrypted_credentials=None
                if secret is None
                else _cipher().encrypt({"secret": secret}, connection_id=connection_id),
            )
        )
        await session.commit()
    return connection_id


def _alerter(
    world: OutboxWorld,
    connection_id: uuid.UUID,
    smtp: SendingSmtpFactory,
    teams: RecordingTransport,
) -> AutomationAlerter:
    settings = NotificationSettings(automation_alert_connection_id=connection_id)
    prober = ConnectionProber(
        IntegrationsSettings(),
        resolver=fake_resolver(),
        smtp_factory=smtp,
        smtp_ssl_factory=smtp,
        http_transport=teams,
    )
    return AutomationAlerter(
        world.factory, settings, _cipher(), prober, link_base="https://jb-one.example.com"
    )


async def test_alert_emails_automation_managers_once(
    world: OutboxWorld, migrated_database: str
) -> None:
    admin = await create_user(migrated_database, roles=(IT_ADMIN,))
    plain = await create_user(migrated_database, roles=(GENERAL_USER,))
    connection_id = await _connection(world, "smtp")
    smtp = SendingSmtpFactory()
    teams = RecordingTransport(lambda request: httpx.Response(200))
    dispatcher = world.make(
        automation_alert_failure_threshold=3, alerter=_alerter(world, connection_id, smtp, teams)
    )

    for _ in range(4):
        await world.emit()
    world.n8n.down = True
    for _ in range(2):
        await dispatcher.dispatch_once()
        world.clock.advance(400)
    assert smtp.messages  # 第一輪 4 次失敗就達門檻（3），寄了一次

    async with world.factory() as session:
        managers = await automation_managers(session)
    manager_emails = {user.email for user in managers}
    assert admin.email in manager_emails and plain.email not in manager_emails
    sent_to = [message["To"] for message in smtp.messages]
    assert sorted(sent_to) == sorted(manager_emails)  # 同一段異常只寄一輪
    body = message_text(smtp.messages[0])
    assert "連續失敗" in body
    assert "https://jb-one.example.com/automation/flows" in body

    async with world.factory() as session:
        rows = list(
            await session.scalars(
                select(NotificationDelivery).where(
                    NotificationDelivery.connection_id == connection_id
                )
            )
        )
    assert len(rows) == len(manager_emails)
    assert {row.status for row in rows} == {"sent"}
    assert all(row.project_id is None for row in rows)


async def test_alert_posts_teams_once(world: OutboxWorld) -> None:
    connection_id = await _connection(world, "teams_webhook")
    smtp = SendingSmtpFactory()
    teams = RecordingTransport(lambda request: httpx.Response(200))
    dispatcher = world.make(
        automation_alert_failure_threshold=2, alerter=_alerter(world, connection_id, smtp, teams)
    )
    await world.emit()
    await world.emit()
    world.n8n.down = True
    await dispatcher.dispatch_once()
    assert len(teams.requests) == 1
    assert smtp.messages == []


async def test_alerter_failure_does_not_break_dispatch(world: OutboxWorld) -> None:
    calls: list[dict[str, Any]] = []

    async def broken(details: dict[str, Any]) -> None:
        calls.append(details)
        raise RuntimeError("boom")

    dispatcher = world.make(automation_alert_failure_threshold=1, alerter=broken)
    event_id = await world.emit()
    world.n8n.down = True
    report = await dispatcher.dispatch_once()
    assert report.retried == 1
    assert len(calls) == 1 and calls[0]["consecutive_failures"] == 1
    assert (await world.event(event_id)).status == "pending"


def test_dispatcher_builds_alerter_only_when_configured(world: OutboxWorld) -> None:
    from jb_one_worker.dispatcher import build_alerter
    from jb_one_worker.settings import DispatcherSettings

    base = {"database_url": "postgresql+asyncpg://x@127.0.0.1:1/x"}
    assert build_alerter(world.factory, DispatcherSettings.model_validate(base)) is None
    connection = str(uuid.uuid4())
    no_key = DispatcherSettings.model_validate(
        {**base, "automation_alert_connection_id": connection}
    )
    assert build_alerter(world.factory, no_key) is None
    configured = DispatcherSettings.model_validate(
        {
            **base,
            "automation_alert_connection_id": connection,
            "integrations_encryption_key": TEST_INTEGRATIONS_KEY,
        }
    )
    assert isinstance(build_alerter(world.factory, configured), AutomationAlerter)
