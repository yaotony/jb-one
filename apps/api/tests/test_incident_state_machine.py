"""異常紀錄狀態機（#48）：7×7 所有轉換逐一驗證（合法的寫事件、非法的丟錯且不變），
人工端點的 409，以及 resolved 後同指紋再觸發開新紀錄。"""

from __future__ import annotations

import itertools
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.permissions import IT_ADMIN
from app.models import Incident, IncidentEvent
from app.models.incidents import INCIDENT_STATUSES
from app.services import incidents as svc
from tests.conftest import ClientFactory, create_user
from tests.incident_helpers import (
    INCIDENTS,
    alert,
    incidents_by_target,
    ops_configure,
    post_alerts,
    reset_ops,
    unique_target,
)
from tests.project_helpers import sign_in

pytestmark = pytest.mark.integration

LEGAL = {
    ("open", "acknowledged"),
    ("open", "diagnosing"),  # A12 自動診斷（#57）
    ("acknowledged", "diagnosing"),
    ("acknowledged", "auto_fixing"),  # 人工直接執行白名單動作（#57）
    ("acknowledged", "waiting_human"),
    ("diagnosing", "auto_fixing"),
    ("diagnosing", "waiting_human"),
    ("auto_fixing", "resolved"),
    ("auto_fixing", "waiting_human"),
    ("waiting_human", "diagnosing"),  # 重新診斷（#57）
    ("waiting_human", "auto_fixing"),  # 人工按「執行建議的修復」（#57）
    ("waiting_human", "resolved"),
    *((status, "false_positive") for status in INCIDENT_STATUSES if status != "false_positive"),
}
ALL_PAIRS = list(itertools.product(INCIDENT_STATUSES, INCIDENT_STATUSES))


@pytest.fixture
async def db(migrated_database: str) -> AsyncIterator[str]:
    await reset_ops(migrated_database)
    yield migrated_database
    await reset_ops(migrated_database)


def test_transition_table_matches_specification() -> None:
    table = {(a, b) for a, targets in svc.TRANSITIONS.items() for b in targets}
    assert table == LEGAL
    assert set(svc.TRANSITIONS) == set(INCIDENT_STATUSES)


@pytest.mark.parametrize(("current", "target"), ALL_PAIRS)
async def test_every_transition(db: str, current: str, target: str) -> None:
    engine = create_async_engine(db)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            outcome = await svc.report_incident(
                session,
                svc.IncidentSignal(rule_code="queue_backlog", target=unique_target("sm")),
            )
            incident = outcome.incident
            assert incident is not None
            incident.status = current
            await session.flush()
            before = await session.scalar(
                select(IncidentEvent.id)
                .where(IncidentEvent.incident_id == incident.id)
                .order_by(IncidentEvent.id.desc())
                .limit(1)
            )
            if (current, target) in LEGAL:
                pending = await svc.transition(
                    session, incident, target, actor="agent", note="測試"
                )
                assert incident.status == target
                assert pending.event.type == "status_change"
                assert pending.event.actor == "agent"
                assert pending.event.payload == {
                    "kind": "status_change",
                    "from": current,
                    "to": target,
                    "note": "測試",
                }
                assert svc.stream_event_type(pending.event) == "incident.updated"
                closed = target in ("resolved", "false_positive")
                assert (incident.resolved_at is not None) == closed
            else:
                with pytest.raises(svc.IllegalTransitionError):
                    await svc.transition(session, incident, target, actor="user")
                assert incident.status == current
                after = await session.scalar(
                    select(IncidentEvent.id)
                    .where(IncidentEvent.incident_id == incident.id)
                    .order_by(IncidentEvent.id.desc())
                    .limit(1)
                )
                assert after == before  # 非法轉換不寫事件
            await session.rollback()
    finally:
        await engine.dispose()


async def test_human_endpoints_follow_state_machine(
    db: str, make_auth_client: ClientFactory
) -> None:
    admin = await create_user(db, roles=(IT_ADMIN,))
    target = unique_target("api")
    async with make_auth_client(configure=ops_configure()) as client:
        await post_alerts(client, alert(target=target))
        [incident] = await incidents_by_target(db, target)
        actor = await sign_in(client, admin)
        url = f"{INCIDENTS}/{incident.id}"

        # open 不能直接解決
        conflict = await actor.post(f"{url}/resolve", {})
        assert conflict.status_code == 409
        assert conflict.json()["error"]["code"] == "CONFLICT"
        assert conflict.json()["error"]["details"] == [
            {"status": "open", "allowed": ["acknowledged", "diagnosing", "false_positive"]}
        ]
        assert (await actor.post(f"{url}/escalate", {})).status_code == 409

        ack = await actor.post(f"{url}/acknowledge", {"note": "我來看"})
        assert ack.status_code == 200, ack.text
        data = ack.json()["data"]
        assert data["status"] == "acknowledged"
        assert data["assigned_to"] == str(admin.id)  # 沒有負責人時指派給確認的人
        assert data["allowed_transitions"] == [
            "auto_fixing",
            "diagnosing",
            "false_positive",
            "waiting_human",
        ]
        assert (await actor.post(f"{url}/acknowledge", {})).status_code == 409

        assert (await actor.post(f"{url}/escalate", {})).json()["data"]["status"] == "waiting_human"
        resolved = await actor.post(f"{url}/resolve", {"note": "已重啟"})
        assert resolved.json()["data"]["status"] == "resolved"
        assert resolved.json()["data"]["resolved_at"] is not None
        assert (await actor.post(f"{url}/resolve", {})).status_code == 409
        assert (await actor.post(f"{url}/escalate", {})).status_code == 409

        # resolved 之後同指紋再觸發 → 新的一筆
        await post_alerts(client, alert(target=target, starts_at=None))
        old, new = await incidents_by_target(db, target)
        assert old.id == incident.id and old.status == "resolved"
        assert new.status == "open"

        # 誤報：任一狀態都可以（包含 resolved），但不能重複
        fp = await actor.post(f"{url}/false-positive", {"note": "其實是誤報"})
        assert fp.status_code == 200 and fp.json()["data"]["status"] == "false_positive"
        assert (await actor.post(f"{url}/false-positive", {})).status_code == 409
        assert fp.json()["data"]["allowed_transitions"] == []

        timeline = (await actor.get(f"{url}/events")).json()["data"]
    changes = [
        (e["payload"]["from"], e["payload"]["to"])
        for e in timeline
        if e["payload"]["kind"] == "status_change"
    ]
    assert changes == [
        ("open", "acknowledged"),
        ("acknowledged", "waiting_human"),
        ("waiting_human", "resolved"),
        ("resolved", "false_positive"),
    ]
    assert all(e["actor"] == "user" for e in timeline if e["type"] == "status_change")


async def test_open_fingerprint_is_unique_in_database(db: str) -> None:
    """部分唯一索引：同指紋只能有一筆未關閉的異常。"""
    from sqlalchemy.exc import IntegrityError

    target = unique_target("uq")
    engine = create_async_engine(db)
    try:
        async with AsyncSession(engine) as session:
            await svc.report_incident(
                session, svc.IncidentSignal(rule_code="queue_backlog", target=target)
            )
            await session.commit()
            first = await session.scalar(select(Incident).where(Incident.target == target))
            assert first is not None
            duplicate = Incident(
                rule_code="queue_backlog",
                target=target,
                fingerprint=first.fingerprint,
                severity="medium",
                status="open",
                source="internal",
                title="重複",
                first_seen=first.first_seen,
                last_seen=first.last_seen,
            )
            session.add(duplicate)
            with pytest.raises(IntegrityError):
                await session.flush()
            await session.rollback()
            duplicate.status = "resolved"
            session.add(duplicate)
            await session.commit()  # 關閉的可以同指紋
    finally:
        await engine.dispose()
