"""Alertmanager webhook（#48）：密鑰、建立、去重合併、恢復不關閉、關閉後開新筆、停用規則、
未知告警、critical／high 通知與靜音時段。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.permissions import IT_ADMIN
from app.models import AlertRule, Incident
from tests.conftest import ClientFactory, create_user
from tests.incident_helpers import (
    INCIDENTS,
    SILENCES,
    alert,
    events_of,
    incidents_by_target,
    notifications_of,
    ops_configure,
    post_alerts,
    reset_ops,
    unique_target,
)
from tests.project_helpers import sign_in

pytestmark = pytest.mark.integration

T0 = datetime(2026, 12, 25, 1, 0, tzinfo=UTC)


@pytest.fixture
async def db(migrated_database: str) -> AsyncIterator[str]:
    await reset_ops(migrated_database)
    yield migrated_database
    await reset_ops(migrated_database)


async def _set_rule(database_url: str, code: str, **values: object) -> None:
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(update(AlertRule).where(AlertRule.code == code).values(**values))
    finally:
        await engine.dispose()


async def _close(database_url: str, incident: Incident, status: str = "resolved") -> None:
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                update(Incident)
                .where(Incident.id == incident.id)
                .values(status=status, resolved_at=datetime.now(UTC))
            )
    finally:
        await engine.dispose()


# ---- 密鑰 ----


@pytest.mark.parametrize(
    ("token", "configured"),
    [(None, True), ("wrong-token-0123456789", True), ("Bearer-less", True), (None, False)],
)
async def test_missing_wrong_or_unconfigured_token_is_401(
    db: str, make_auth_client: ClientFactory, token: str | None, configured: bool
) -> None:
    target = unique_target()
    configure = ops_configure() if configured else ops_configure(token=None)
    async with make_auth_client(configure=configure) as client:
        response = await post_alerts(client, alert(target=target), token=token)
        assert response.status_code == 401
        body = response.json()
        assert body["success"] is False and body["error"]["code"] == "UNAUTHORIZED"
        # 未認證時不解析內容：壞掉的 JSON 也是 401
        broken = await client.post(
            "/api/v1/ops/alerts/webhook",
            content=b"{not json",
            headers={} if token is None else {"Authorization": f"Bearer {token}"},
        )
        assert broken.status_code == 401
    assert await incidents_by_target(db, target) == []


async def test_invalid_payload_with_valid_token_is_422(
    db: str, make_auth_client: ClientFactory
) -> None:
    async with make_auth_client(configure=ops_configure()) as client:
        response = await client.post(
            "/api/v1/ops/alerts/webhook",
            json={"alerts": [{"status": "exploded"}]},
            headers={"Authorization": "Bearer test-webhook-token-0123456789"},
        )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


# ---- 建立、去重、恢復 ----


async def test_firing_creates_then_dedupes_and_merges(
    db: str, make_auth_client: ClientFactory
) -> None:
    target = unique_target("api")
    async with make_auth_client(configure=ops_configure()) as client:
        first = await post_alerts(client, alert(target=target, starts_at=T0))
        assert first.status_code == 200, first.text
        assert first.json()["data"] == {
            "received": 1,
            "created": 1,
            "merged": 0,
            "repeated": 0,
            "recovered": 0,
            "ignored": 0,
        }
        # Alertmanager 的重複通知（同一個 startsAt）只更新 last_seen
        repeat = await post_alerts(client, alert(target=target, starts_at=T0))
        assert repeat.json()["data"]["repeated"] == 1
        [incident] = await incidents_by_target(db, target)
        assert incident.occurrence_count == 1
        assert incident.fingerprint == f"api_5xx_ratio:{target}"
        assert (incident.status, incident.source, incident.severity) == (
            "open",
            "alertmanager",
            "high",
        )
        assert incident.service == "api"
        assert incident.title == "api_5xx_ratio 觸發"

        # 新的一次觸發（startsAt 不同）合併到同一筆並遞增次數
        merged = await post_alerts(
            client, alert(target=target, starts_at=T0 + timedelta(minutes=30))
        )
        assert merged.json()["data"]["merged"] == 1
        [incident] = await incidents_by_target(db, target)
        assert incident.occurrence_count == 2

        # resolved：標記來源已恢復，不關閉
        recovered = await post_alerts(
            client,
            alert(target=target, status="resolved", ends_at=T0 + timedelta(minutes=40)),
        )
        assert recovered.json()["data"]["recovered"] == 1
        [incident] = await incidents_by_target(db, target)
        assert incident.status == "open"
        assert incident.source_recovered_at == T0 + timedelta(minutes=40)
        again = await post_alerts(client, alert(target=target, status="resolved"))
        assert again.json()["data"]["ignored"] == 1

        # 恢復後同一個 startsAt 再來也算新的一次（清掉「已恢復」）
        await post_alerts(client, alert(target=target, starts_at=T0 + timedelta(minutes=30)))
        [incident] = await incidents_by_target(db, target)
        assert incident.occurrence_count == 3
        assert incident.source_recovered_at is None

    kinds = [e.payload["kind"] for e in await events_of(db, incident.id)]
    assert kinds == ["created", "notified", "merged", "recovered", "merged"]


@pytest.mark.parametrize("closed", ["resolved", "false_positive"])
async def test_closed_incident_reopens_as_new_record(
    db: str, make_auth_client: ClientFactory, closed: str
) -> None:
    target = unique_target()
    async with make_auth_client(configure=ops_configure()) as client:
        await post_alerts(client, alert(target=target, starts_at=T0))
        [first] = await incidents_by_target(db, target)
        await _close(db, first, closed)
        await post_alerts(client, alert(target=target, starts_at=T0))
    first_again, second = await incidents_by_target(db, target)
    assert first_again.id == first.id and first_again.status == closed
    assert second.id != first.id and second.status == "open" and second.occurrence_count == 1
    assert second.fingerprint == first.fingerprint


async def test_resolved_without_open_incident_is_ignored(
    db: str, make_auth_client: ClientFactory
) -> None:
    async with make_auth_client(configure=ops_configure()) as client:
        response = await post_alerts(client, alert(target=unique_target(), status="resolved"))
    assert response.json()["data"]["ignored"] == 1


async def test_disabled_rule_is_ignored(db: str, make_auth_client: ClientFactory) -> None:
    await _set_rule(db, "api_p95_latency", enabled=False)
    target = unique_target()
    async with make_auth_client(configure=ops_configure()) as client:
        response = await post_alerts(client, alert("api_p95_latency", target=target))
    assert response.json()["data"]["ignored"] == 1
    assert await incidents_by_target(db, target) == []


async def test_unknown_alert_uses_alertname_labels_and_severity(
    db: str, make_auth_client: ClientFactory
) -> None:
    instance = unique_target("loki")
    async with make_auth_client(configure=ops_configure()) as client:
        response = await post_alerts(
            client,
            alert(
                "JbOneMonitoringTargetDown",
                use_alertname_only=True,
                severity="warning",
                labels={"job": "loki", "instance": instance},
            ),
        )
    assert response.json()["data"]["created"] == 1
    [incident] = await incidents_by_target(db, f"{instance}/loki")
    assert incident.rule_code == "JbOneMonitoringTargetDown"
    assert incident.severity == "medium"  # warning → medium
    assert incident.service == "loki"


async def test_batch_processes_each_alert(db: str, make_auth_client: ClientFactory) -> None:
    a, b = unique_target(), unique_target()
    async with make_auth_client(configure=ops_configure()) as client:
        response = await post_alerts(
            client, alert(target=a), alert("queue_backlog", target=b), alert(target=a)
        )
    assert response.json()["data"] == {
        "received": 3,
        "created": 2,
        "merged": 0,
        "repeated": 1,
        "recovered": 0,
        "ignored": 0,
    }


# ---- 通知與靜音 ----


async def test_notifications_follow_severity_routing(
    db: str, make_auth_client: ClientFactory
) -> None:
    """P7-h #60：預設路由 critical／high 平台內＋Teams＋Email、medium／low 只有平台內
    （#48 時 medium 不通知；沒有指定 Teams／Email 連線時只送平台內）。"""
    admin = await create_user(db, roles=(IT_ADMIN,))
    async with make_auth_client(configure=ops_configure()) as client:
        await post_alerts(client, alert("service_unhealthy", target=unique_target()))
        await post_alerts(client, alert("queue_backlog", target=unique_target()))  # medium
    notes = await notifications_of(db, admin.id)
    assert sorted(n.severity or "" for n in notes) == ["critical", "medium"]
    notes = [n for n in notes if n.severity == "critical"]
    assert notes[0].severity == "critical"
    assert notes[0].category == "incident"
    assert notes[0].title.startswith("［嚴重］")
    assert notes[0].link == f"/ops/incidents/{notes[0].resource_id}"


async def test_silence_window_records_but_does_not_notify(
    db: str, make_auth_client: ClientFactory
) -> None:
    admin = await create_user(db, roles=(IT_ADMIN,))
    target = unique_target()
    now = datetime.now(UTC)
    async with make_auth_client(configure=ops_configure()) as client:
        actor = await sign_in(client, admin)
        created = await actor.post(
            SILENCES,
            {
                "rule_code": "service_unhealthy",
                "starts_at": (now - timedelta(minutes=5)).isoformat(),
                "ends_at": (now + timedelta(hours=1)).isoformat(),
                "reason": "排程維護",
            },
        )
        assert created.status_code == 201, created.text
        await post_alerts(client, alert("service_unhealthy", target=target))
        [incident] = await incidents_by_target(db, target)
        timeline = await actor.get(f"{INCIDENTS}/{incident.id}/events")
    assert await notifications_of(db, admin.id) == []
    kinds = [e["payload"]["kind"] for e in timeline.json()["data"]]
    assert kinds == ["created", "silenced"]
    silenced = timeline.json()["data"][1]
    assert silenced["event_type"] == "incident.action"
    assert silenced["payload"]["silence_id"] == created.json()["data"]["id"]
    assert silenced["payload"]["reason"] == "排程維護"
