"""事件投遞到 n8n（#69）：簽章、冪等、退避、永久失敗、連續失敗告警與恢復、停機補投。

只需要 PostgreSQL（不需要 Redis）；n8n 是測試內的 ASGI 假伺服器（`tests/outbox_helpers.py`），
CI 不起真的 n8n。
"""

from __future__ import annotations

import hmac
import json
from collections.abc import AsyncIterator
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app.models import AuditLog, EventOutbox
from app.services import events
from app.services.event_delivery import (
    DELIVERY_FAILED_ACTION,
    DELIVERY_RECOVERED_ACTION,
    backoff_seconds,
    sign,
)
from tests.outbox_helpers import SECRET, OutboxWorld, automation_settings, outbox_world

pytestmark = pytest.mark.integration


@pytest.fixture
async def world(migrated_database: str) -> AsyncIterator[OutboxWorld]:
    async with outbox_world(migrated_database) as value:
        yield value


async def _audits(world: OutboxWorld, action: str) -> list[AuditLog]:
    async with world.factory() as session:
        return list(
            await session.scalars(
                select(AuditLog)
                .where(AuditLog.action == action, AuditLog.resource_id == "n8n")
                .where(AuditLog.created_at >= world.since)
            )
        )


async def test_emit_event_shares_the_business_transaction(world: OutboxWorld) -> None:
    async with world.factory() as session:
        rolled_back = await events.emit_event(
            session, events.AGENT_TASK_FAILED, project_id=None, actor_user_id=None, data={}
        )
        rolled_back_id = rolled_back.id
        await session.rollback()
    async with world.factory() as session:
        assert await session.get(EventOutbox, rolled_back_id) is None

    event_id = await world.emit()
    row = await world.event(event_id)
    assert (row.status, row.attempts, row.delivered_at) == ("pending", 0, None)

    with pytest.raises(ValueError, match="未定義的事件型別"):
        async with world.factory() as session:
            await events.emit_event(
                session, "record.unknown", project_id=None, actor_user_id=None, data={}
            )


async def test_delivers_signed_event_with_id_in_header_and_body(world: OutboxWorld) -> None:
    event_id = await world.emit()
    report = await world.make().dispatch_once()
    assert (report.claimed, report.delivered) == (1, 1)

    [received] = world.n8n.bodies_for(event_id)
    assert received.signature_ok
    body = json.loads(received.body)
    assert body["event_id"] == str(event_id)
    assert body["event_type"] == "specification.confirmed"
    assert body["schema_version"] == 1
    assert set(body) == {
        "schema_version",
        "event_id",
        "event_type",
        "occurred_at",
        "project_id",
        "actor_user_id",
        "data",
    }
    assert received.headers["x-jb-event-type"] == "specification.confirmed"
    expected = sign(SECRET, received.headers["x-jb-timestamp"], received.body)
    assert received.headers["x-jb-signature"] == expected

    row = await world.event(event_id)
    assert (row.status, row.attempts, row.last_error) == ("delivered", 1, None)
    assert row.delivered_at is not None
    # 已投遞的不會再送
    assert (await world.make().dispatch_once()).claimed == 0


async def test_5xx_backs_off_then_resends_identical_body(world: OutboxWorld) -> None:
    event_id = await world.emit()
    world.n8n.responses = [503, 502]
    dispatcher = world.make()

    first = await dispatcher.dispatch_once()
    assert first.retried == 1
    row = await world.event(event_id)
    assert (row.status, row.attempts) == ("pending", 1)
    assert row.last_error is not None and row.last_error.startswith("HTTP 503")
    assert row.next_attempt_at == world.clock() + timedelta(seconds=10)

    # 還沒到期：不送
    assert (await dispatcher.dispatch_once()).claimed == 0
    world.clock.advance(10)
    assert (await dispatcher.dispatch_once()).retried == 1
    row = await world.event(event_id)
    assert row.attempts == 2
    assert row.next_attempt_at == world.clock() + timedelta(seconds=20)  # 指數退避

    world.clock.advance(20)
    assert (await dispatcher.dispatch_once()).delivered == 1
    row = await world.event(event_id)
    assert (row.status, row.attempts) == ("delivered", 3)

    sent = world.n8n.bodies_for(event_id)
    assert len(sent) == 3
    # 同一個事件重送：事件 ID（header 與 body）與 body bytes 完全相同，每次重新簽章
    assert {r.body for r in sent} == {sent[0].body}
    assert {r.headers["x-jb-event-id"] for r in sent} == {str(event_id)}
    assert all(r.signature_ok for r in sent)
    assert json.loads(sent[0].body)["event_id"] == str(event_id)


async def test_receiver_deduplicates_by_event_id(world: OutboxWorld) -> None:
    """at-least-once：同一事件再送一次（例如租約到期重送），接收端靠事件 ID 只處理一次。"""
    event_id = await world.emit()
    assert (await world.make().dispatch_once()).delivered == 1
    async with world.factory() as session:
        await session.execute(
            update(EventOutbox)
            .where(EventOutbox.id == event_id)
            .values(status="pending", next_attempt_at=world.clock())
        )
        await session.commit()
    assert (await world.make().dispatch_once()).delivered == 1
    sent = world.n8n.bodies_for(event_id)
    assert [r.duplicate for r in sent] == [False, True]
    assert world.n8n.processed.count(str(event_id)) == 1
    assert sent[0].body == sent[1].body


async def test_backoff_is_capped(world: OutboxWorld) -> None:
    settings = automation_settings(
        automation_retry_base_seconds=10, automation_retry_max_seconds=60
    )
    assert [backoff_seconds(settings, n) for n in (1, 2, 3, 4, 5, 50)] == [
        10,
        20,
        40,
        60,
        60,
        60,
    ]


async def test_timeout_and_connection_errors_retry(world: OutboxWorld) -> None:
    event_id = await world.emit()
    world.n8n.timeout = True
    assert (await world.make().dispatch_once()).retried == 1
    row = await world.event(event_id)
    assert row.status == "pending" and row.last_error is not None and "逾時" in row.last_error

    world.n8n.timeout = False
    world.n8n.down = True
    world.clock.advance(10)
    assert (await world.make().dispatch_once()).retried == 1
    row = await world.event(event_id)
    assert row.attempts == 2 and row.last_error is not None and "連線失敗" in row.last_error


async def test_4xx_marks_failed_without_retry_but_404_retries(world: OutboxWorld) -> None:
    bad = await world.emit()
    world.n8n.responses = [400]
    assert (await world.make().dispatch_once()).failed == 1
    row = await world.event(bad)
    assert (row.status, row.attempts) == ("failed", 1)
    assert row.last_error is not None and row.last_error.startswith("HTTP 400")
    world.clock.advance(3600)
    assert (await world.make().dispatch_once()).claimed == 0
    assert len(world.n8n.bodies_for(bad)) == 1

    # 驗章失敗（secret 不一致）→ 401，也是永久失敗
    wrong = await world.emit()
    assert (await world.make(n8n_webhook_secret="x" * 40).dispatch_once()).failed == 1
    row = await world.event(wrong)
    assert row.status == "failed" and row.last_error is not None
    assert row.last_error.startswith("HTTP 401")

    # 404：n8n 的 webhook 還沒註冊（重啟中、流程停用）→ 留在 pending 退避重試
    missing = await world.emit()
    world.n8n.responses = [404]
    assert (await world.make().dispatch_once()).retried == 1
    assert (await world.event(missing)).status == "pending"


async def test_429_respects_retry_after(world: OutboxWorld) -> None:
    event_id = await world.emit()
    world.n8n.responses = [429]
    world.n8n.retry_after = "120"
    assert (await world.make().dispatch_once()).retried == 1
    row = await world.event(event_id)
    assert row.status == "pending"
    assert row.next_attempt_at == world.clock() + timedelta(seconds=120)


async def test_consecutive_failures_write_one_alert_then_recovery(world: OutboxWorld) -> None:
    ids = [await world.emit() for _ in range(4)]
    world.n8n.down = True
    dispatcher = world.make(automation_alert_failure_threshold=3)

    report = await dispatcher.dispatch_once()
    assert report.retried == 4
    [alert] = await _audits(world, DELIVERY_FAILED_ACTION)
    assert alert.user_id is None and alert.resource_type == "automation_channel"
    assert alert.details["consecutive_failures"] == 3
    assert alert.details["pending_events"] == 4
    assert "連線失敗" in alert.details["last_error"]
    state = await world.state()
    assert state is not None and state.alerting and state.consecutive_failures == 4

    # 還在失敗：不重複告警
    world.clock.advance(300)
    await dispatcher.dispatch_once()
    assert len(await _audits(world, DELIVERY_FAILED_ACTION)) == 1

    # 恢復：寫一筆 recovered，退避中的事件改成立即可送，下一輪全部補投
    for event_id in ids[1:]:
        async with world.factory() as session:
            await session.execute(
                update(EventOutbox)
                .where(EventOutbox.id == event_id)
                .values(next_attempt_at=world.clock() + timedelta(hours=1))
            )
            await session.commit()
    async with world.factory() as session:
        await session.execute(
            update(EventOutbox)
            .where(EventOutbox.id == ids[0])
            .values(next_attempt_at=world.clock())
        )
        await session.commit()
    world.n8n.down = False
    assert (await dispatcher.dispatch_once()).delivered == 1
    [recovered] = await _audits(world, DELIVERY_RECOVERED_ACTION)
    assert recovered.details["failed_attempts"] == 8
    assert recovered.details["outage_seconds"] == 300
    state = await world.state()
    assert state is not None and not state.alerting and state.consecutive_failures == 0

    assert (await dispatcher.dispatch_once()).delivered == 3
    statuses = {(await world.event(event_id)).status for event_id in ids}
    assert statuses == {"delivered"}


async def test_alert_after_failure_duration(world: OutboxWorld) -> None:
    await world.emit()
    world.n8n.responses = [503, 503]
    dispatcher = world.make(
        automation_alert_failure_threshold=100, automation_alert_after_seconds=60
    )
    await dispatcher.dispatch_once()
    assert await _audits(world, DELIVERY_FAILED_ACTION) == []
    world.clock.advance(61)
    await dispatcher.dispatch_once()
    [alert] = await _audits(world, DELIVERY_FAILED_ACTION)
    assert alert.details["consecutive_failures"] == 2


async def test_n8n_down_keeps_events_then_delivers_after_recovery(world: OutboxWorld) -> None:
    event_id = await world.emit()
    world.n8n.down = True
    for _ in range(3):
        await world.make().dispatch_once()
        world.clock.advance(300)
    row = await world.event(event_id)
    assert row.status == "pending" and row.attempts == 3

    world.n8n.down = False
    assert (await world.make().dispatch_once()).delivered == 1
    assert world.n8n.processed == [str(event_id)]


async def test_without_webhook_url_dispatch_is_skipped(world: OutboxWorld) -> None:
    event_id = await world.emit()
    report = await world.make(n8n_webhook_url=None, n8n_webhook_secret=None).dispatch_once()
    assert report.skipped and report.claimed == 0
    row = await world.event(event_id)
    assert (row.status, row.attempts) == ("pending", 0)
    assert world.n8n.received == []


def test_webhook_url_requires_secret() -> None:
    with pytest.raises(ValueError, match="N8N_WEBHOOK_SECRET"):
        automation_settings(n8n_webhook_secret=None)
    with pytest.raises(ValueError, match="32"):
        automation_settings(n8n_webhook_secret="short")
    with pytest.raises(ValueError, match="英數字"):
        automation_settings(n8n_webhook_secret="a" * 32 + "'\"")
    settings = automation_settings(n8n_webhook_url="", n8n_webhook_secret="")
    assert not settings.delivery_enabled


def test_signature_matches_reference_vector() -> None:
    """固定向量：n8n 範例流程（JavaScript）與平台（Python）的簽章算法要一致。

    `integrations/n8n/README.md` 列出同一組向量，可以在 n8n 的 Code 節點自行比對。
    """
    body = b'{"event_id":"00000000-0000-0000-0000-000000000001"}'
    assert sign("k" * 32, "1700000000", body) == (
        "sha256=" + hmac.new(b"k" * 32, b"1700000000." + body, "sha256").hexdigest()
    )


async def test_leased_event_is_not_claimed_again_until_lease_expires(world: OutboxWorld) -> None:
    """另一個投遞程序認領中（或認領後掛掉）的事件：租約到期前不會被再送，到期後補送。"""
    event_id = await world.emit()
    async with world.factory() as session:
        await session.execute(
            update(EventOutbox)
            .where(EventOutbox.id == event_id)
            .values(locked_until=world.clock() + timedelta(seconds=120))
        )
        await session.commit()
    assert (await world.make().dispatch_once()).claimed == 0
    world.clock.advance(121)
    assert (await world.make().dispatch_once()).delivered == 1
    row = await world.event(event_id)
    assert row.status == "delivered" and row.locked_until is None


async def test_recovery_does_not_reset_leased_events(world: OutboxWorld) -> None:
    backoff, leased, trigger = [await world.emit() for _ in range(3)]
    world.n8n.down = True
    await world.make(automation_alert_failure_threshold=1).dispatch_once()
    later = world.clock() + timedelta(hours=1)
    async with world.factory() as session:
        await session.execute(
            update(EventOutbox).where(EventOutbox.id == backoff).values(next_attempt_at=later)
        )
        await session.execute(
            update(EventOutbox)
            .where(EventOutbox.id == leased)
            .values(next_attempt_at=later, locked_until=later)
        )
        await session.execute(
            update(EventOutbox)
            .where(EventOutbox.id == trigger)
            .values(next_attempt_at=world.clock())
        )
        await session.commit()
    world.n8n.down = False
    assert (await world.make().dispatch_once()).delivered == 1
    assert (await world.event(backoff)).next_attempt_at == world.clock()
    assert (await world.event(leased)).next_attempt_at == later
