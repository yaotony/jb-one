"""異常紀錄 API（#48）：列表篩選與分頁、詳情、時間軸、指派、備註、權限矩陣、SSE 事件序列。"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import update
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.permissions import (
    AUDITOR,
    DEPARTMENT_ADMIN,
    DEVELOPER,
    GENERAL_USER,
    IT_ADMIN,
    PROJECT_OWNER,
    ROLES,
    SYSTEM_ADMIN,
)
from app.models import Incident
from tests.conftest import ClientFactory, create_user
from tests.incident_helpers import (
    INCIDENTS,
    NOTIFICATIONS,
    OPS_TICKET,
    OVERVIEW,
    RULES_PATH,
    SILENCES,
    alert,
    incidents_by_target,
    ops_configure,
    post_alerts,
    reset_ops,
    unique_target,
)
from tests.project_helpers import Actor, make_project, sign_in
from tests.task_helpers import TICKET, open_sse

pytestmark = pytest.mark.integration

T0 = datetime(2026, 12, 20, 0, 0, tzinfo=UTC)


@pytest.fixture
async def db(migrated_database: str) -> AsyncIterator[str]:
    await reset_ops(migrated_database)
    yield migrated_database
    await reset_ops(migrated_database)


async def _seen(database_url: str, incident: Incident, first: datetime, last: datetime) -> None:
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                update(Incident)
                .where(Incident.id == incident.id)
                .values(first_seen=first, last_seen=last)
            )
    finally:
        await engine.dispose()


async def _one(database_url: str, target: str) -> Incident:
    [incident] = await incidents_by_target(database_url, target)
    return incident


def _ids(response: httpx.Response) -> list[str]:
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["data"]]


# ---- 列表、詳情、時間軸 ----


async def test_list_filters_and_pagination(db: str, make_auth_client: ClientFactory) -> None:
    admin = await create_user(db, roles=(IT_ADMIN,))
    app_id = uuid.uuid4()
    t_critical, t_medium, t_app = unique_target(), unique_target(), unique_target()
    async with make_auth_client(configure=ops_configure()) as client:
        await post_alerts(
            client,
            alert("service_unhealthy", target=t_critical, labels={"service": "redis"}),
            alert("queue_backlog", target=t_medium),
            alert("api_5xx_ratio", target=t_app, labels={"application_id": str(app_id)}),
        )
        critical, medium, with_app = (
            await _one(db, t_critical),
            await _one(db, t_medium),
            await _one(db, t_app),
        )
        await _seen(db, critical, T0, T0 + timedelta(hours=1))
        await _seen(db, medium, T0 + timedelta(days=2), T0 + timedelta(days=3))
        await _seen(db, with_app, T0 + timedelta(days=5), T0 + timedelta(days=5, hours=1))
        actor = await sign_in(client, admin)

        all_ids = _ids(await actor.get(INCIDENTS))
        assert all_ids == [str(with_app.id), str(medium.id), str(critical.id)]  # last_seen 新到舊
        assert _ids(
            await actor.client.get(
                INCIDENTS,
                headers=actor.headers,
                params=[("severity", "critical"), ("severity", "medium")],
            )
        ) == [str(medium.id), str(critical.id)]
        assert _ids(await actor.get(INCIDENTS, service="redis")) == [str(critical.id)]
        # 告警沒帶 service 時用規則的預設服務（queue_backlog → worker）
        assert _ids(await actor.get(INCIDENTS, service="worker")) == [str(medium.id)]
        assert _ids(await actor.get(INCIDENTS, application_id=str(app_id))) == [str(with_app.id)]
        assert _ids(await actor.get(INCIDENTS, rule_code="queue_backlog")) == [str(medium.id)]
        # 時間區間：與區間重疊
        window = {
            "from": (T0 + timedelta(days=1)).isoformat(),
            "to": (T0 + timedelta(days=4)).isoformat(),
        }
        assert _ids(await actor.get(INCIDENTS, **window)) == [str(medium.id)]

        ack = await actor.post(f"{INCIDENTS}/{medium.id}/acknowledge", {})
        assert ack.status_code == 200
        assert _ids(await actor.get(INCIDENTS, status="acknowledged")) == [str(medium.id)]
        fp = await actor.post(f"{INCIDENTS}/{critical.id}/false-positive", {})
        assert fp.status_code == 200
        assert _ids(await actor.get(INCIDENTS, open_only="true")) == [
            str(with_app.id),
            str(medium.id),
        ]
        assert _ids(await actor.get(INCIDENTS, assigned_to=str(admin.id))) == [str(medium.id)]

        page = await actor.get(INCIDENTS, page=2, page_size=2)
        assert _ids(page) == [str(critical.id)]
        assert page.json()["meta"] == {"page": 2, "page_size": 2, "total": 3}
        assert (await actor.get(INCIDENTS, severity="urgent")).status_code == 422


async def test_detail_and_timeline(db: str, make_auth_client: ClientFactory) -> None:
    admin = await create_user(db, roles=(IT_ADMIN,))
    target = unique_target()
    async with make_auth_client(configure=ops_configure()) as client:
        await post_alerts(client, alert("disk_usage", target=target, labels={"mountpoint": "/"}))
        incident = await _one(db, target)
        actor = await sign_in(client, admin)
        detail = await actor.get(f"{INCIDENTS}/{incident.id}")
        assert detail.status_code == 200
        data = detail.json()["data"]
        assert data["rule_code"] == "disk_usage"
        assert data["severity"] == "high"
        assert data["status"] == "open"
        assert data["diagnosis"] is None
        assert data["allowed_transitions"] == ["acknowledged", "diagnosing", "false_positive"]
        assert data["occurrence_count"] == 1
        assert (await actor.get(f"{INCIDENTS}/{uuid.uuid4()}")).status_code == 404

        note = await actor.post(f"{INCIDENTS}/{incident.id}/notes", {"note": "先清 log 目錄"})
        assert note.status_code == 201
        assert note.json()["data"]["event_type"] == "incident.action"
        assert (
            await actor.post(f"{INCIDENTS}/{incident.id}/notes", {"note": ""})
        ).status_code == 422

        timeline = (await actor.get(f"{INCIDENTS}/{incident.id}/events")).json()["data"]
    assert [(e["type"], e["payload"]["kind"], e["event_type"]) for e in timeline] == [
        ("alert", "created", "incident.created"),
        ("note", "notified", "incident.action"),
        ("note", "note", "incident.action"),
    ]
    created = timeline[0]
    assert created["actor"] == "system"
    assert created["payload"]["details"]["labels"]["mountpoint"] == "/"
    assert timeline[2]["actor"] == "user" and timeline[2]["actor_user_id"] == str(admin.id)
    assert timeline[2]["payload"]["note"] == "先清 log 目錄"
    assert [e["id"] for e in timeline] == sorted(e["id"] for e in timeline)


async def test_assign_validates_assignee_and_closed_state(
    db: str, make_auth_client: ClientFactory
) -> None:
    admin = await create_user(db, roles=(IT_ADMIN,))
    colleague = await create_user(db, roles=(SYSTEM_ADMIN,))
    member = await create_user(db, roles=(GENERAL_USER,))
    target = unique_target()
    async with make_auth_client(configure=ops_configure()) as client:
        await post_alerts(client, alert(target=target))
        incident = await _one(db, target)
        actor = await sign_in(client, admin)
        url = f"{INCIDENTS}/{incident.id}/assign"

        assigned = await actor.post(url, {"assignee_id": str(colleague.id), "note": "交給你"})
        assert assigned.status_code == 200
        assert assigned.json()["data"]["assigned_to"] == str(colleague.id)
        no_permission = await actor.post(url, {"assignee_id": str(member.id)})
        assert no_permission.status_code == 422
        missing = await actor.post(url, {"assignee_id": str(uuid.uuid4())})
        assert missing.status_code == 422
        cleared = await actor.post(url, {"assignee_id": None})
        assert cleared.json()["data"]["assigned_to"] is None

        await actor.post(f"{INCIDENTS}/{incident.id}/false-positive", {})
        closed = await actor.post(url, {"assignee_id": str(admin.id)})
        assert closed.status_code == 409

        timeline = (await actor.get(f"{INCIDENTS}/{incident.id}/events")).json()["data"]
    assigned_events = [e for e in timeline if e["payload"]["kind"] == "assigned"]
    assert [(e["payload"]["to"], e["event_type"]) for e in assigned_events] == [
        (str(colleague.id), "incident.updated"),
        (None, "incident.updated"),
    ]
    assert assigned_events[0]["payload"]["note"] == "交給你"


# ---- 權限矩陣 ----

READ_ROLES = {SYSTEM_ADMIN, IT_ADMIN, AUDITOR}
MANAGE_ROLES = {SYSTEM_ADMIN, IT_ADMIN}


async def _matrix_calls(actor: Actor, incident_id: str, silence_id: str) -> dict[str, int]:
    base = f"{INCIDENTS}/{incident_id}"
    calls: dict[str, httpx.Response] = {
        "list": await actor.get(INCIDENTS),
        "detail": await actor.get(base),
        "timeline": await actor.get(f"{base}/events"),
        "ticket": await actor.post(OPS_TICKET, {}),
        "rules": await actor.get(RULES_PATH),
        "silences": await actor.get(SILENCES),
        "overview": await actor.get(OVERVIEW),
        "note": await actor.post(f"{base}/notes", {"note": "矩陣"}),
        "assign": await actor.post(f"{base}/assign", {"assignee_id": None}),
        "acknowledge": await actor.post(f"{base}/acknowledge", {}),
        "patch_rule": await actor.patch(
            f"{RULES_PATH}/queue_backlog", {"thresholds": {"max_length": 30}}
        ),
        "disable_rule": await actor.post(f"{RULES_PATH}/slow_query/disable", {}),
        "enable_rule": await actor.post(f"{RULES_PATH}/slow_query/enable", {}),
        "update_silence": await actor.patch(f"{SILENCES}/{silence_id}", {"reason": "矩陣"}),
        "notifications": await actor.get(NOTIFICATIONS),
    }
    return {name: response.status_code for name, response in calls.items()}


_READ_CALLS = ("list", "detail", "timeline", "ticket", "rules", "silences")
_MANAGE_CALLS = ("note", "assign", "acknowledge")
_RULE_CALLS = ("patch_rule", "disable_rule", "enable_rule", "update_silence")


def test_matrix_covers_every_builtin_role() -> None:
    assert {role.code for role in ROLES} == {
        SYSTEM_ADMIN,
        IT_ADMIN,
        DEPARTMENT_ADMIN,
        PROJECT_OWNER,
        DEVELOPER,
        GENERAL_USER,
        AUDITOR,
    }


@pytest.mark.parametrize("role", [role.code for role in ROLES])
async def test_permission_matrix(role: str, db: str, make_auth_client: ClientFactory) -> None:
    admin = await create_user(db, roles=(IT_ADMIN,))
    account = await create_user(db, roles=(role,))
    target = unique_target()
    now = datetime.now(UTC)
    async with make_auth_client(configure=ops_configure()) as client:
        await post_alerts(client, alert("queue_backlog", target=target))
        incident = await _one(db, target)
        owner = await sign_in(client, admin)
        silence = await owner.post(
            SILENCES,
            {
                "rule_code": "queue_backlog",
                "starts_at": now.isoformat(),
                "ends_at": (now + timedelta(hours=1)).isoformat(),
                "reason": "矩陣",
            },
        )
        assert silence.status_code == 201
        actor = await sign_in(client, account)
        statuses = await _matrix_calls(actor, str(incident.id), silence.json()["data"]["id"])
    expected_read = 200 if role in READ_ROLES else 403
    expected_manage = 2 if role in MANAGE_ROLES else 4
    for name in _READ_CALLS:
        assert statuses[name] == expected_read, (role, name, statuses[name])
    assert statuses["overview"] == expected_read, role  # ops.overview.read 與 read 類相同
    for name in _MANAGE_CALLS:
        assert statuses[name] // 100 == expected_manage, (role, name, statuses[name])
    for name in _RULE_CALLS:
        assert statuses[name] // 100 == expected_manage, (role, name, statuses[name])
    assert statuses["notifications"] == 200  # 登入即可看自己的通知


async def test_requires_login(db: str, make_auth_client: ClientFactory) -> None:
    async with make_auth_client(configure=ops_configure()) as client:
        for method, path in (
            ("GET", INCIDENTS),
            ("GET", f"{INCIDENTS}/{uuid.uuid4()}"),
            ("POST", f"{INCIDENTS}/{uuid.uuid4()}/acknowledge"),
            ("GET", RULES_PATH),
            ("PATCH", f"{RULES_PATH}/queue_backlog"),
            ("GET", SILENCES),
            ("GET", OVERVIEW),
            ("POST", OPS_TICKET),
            ("GET", NOTIFICATIONS),
        ):
            response = await client.request(method, path, json={})
            assert response.status_code == 401, (method, path)


# ---- SSE ----


async def _ticket(actor: Actor) -> str:
    response = await actor.post(OPS_TICKET, {})
    assert response.status_code == 200, response.text
    data: dict[str, Any] = response.json()["data"]
    assert data["expires_in"] == 60
    ticket: str = data["ticket"]
    return ticket


async def test_sse_streams_incident_events_in_order(
    db: str, make_auth_client: ClientFactory
) -> None:
    admin = await create_user(db, roles=(IT_ADMIN,))
    target = unique_target()
    holder: list[FastAPI] = []
    async with make_auth_client(configure=ops_configure(holder)) as client:
        actor = await sign_in(client, admin)
        app = holder[0]
        stream = await open_sse(app, f"{INCIDENTS}/events?ticket={await _ticket(actor)}")
        assert stream.status == 200
        assert stream.headers["content-type"].startswith("text/event-stream")
        try:
            await post_alerts(client, alert(target=target))
            incident = await _one(db, target)
            await actor.post(f"{INCIDENTS}/{incident.id}/acknowledge", {})
            await actor.post(f"{INCIDENTS}/{incident.id}/notes", {"note": "處理中"})
            events = await stream.wait_for(
                lambda evs: any(e.data.get("payload", {}).get("kind") == "note" for e in evs)
            )
        finally:
            await stream.close()
    mine = [
        e for e in events if e.event != "heartbeat" and e.data["incident_id"] == str(incident.id)
    ]
    assert [(e.event, e.data["payload"]["kind"]) for e in mine] == [
        ("incident.created", "created"),
        ("incident.action", "notified"),
        ("incident.updated", "status_change"),
        ("incident.updated", "assigned"),
        ("incident.action", "note"),
    ]
    assert [e.id for e in mine] == sorted(e.id for e in mine if e.id is not None)
    assert mine[2].data["incident"]["status"] in ("acknowledged",)
    assert mine[2].data["payload"]["to"] == "acknowledged"

    # Last-Event-ID 重連：補發之後的事件；只看這筆異常
    async with make_auth_client(configure=ops_configure(holder)) as client:
        actor = await sign_in(client, admin)
        app = holder[-1]
        url = (
            f"{INCIDENTS}/events?ticket={await _ticket(actor)}"
            f"&incident_id={incident.id}&last_event_id={mine[1].id}"
        )
        replay = await open_sse(app, url)
        try:
            replayed = await replay.wait_for(lambda evs: len([e for e in evs if e.id]) >= 3)
        finally:
            await replay.close()
    assert [e.data["payload"]["kind"] for e in replayed if e.id] == [
        "status_change",
        "assigned",
        "note",
    ]


async def test_sse_ticket_rules(db: str, make_auth_client: ClientFactory) -> None:
    admin = await create_user(db, roles=(IT_ADMIN,))
    owner = await create_user(db, roles=(PROJECT_OWNER,))
    holder: list[FastAPI] = []
    async with make_auth_client(configure=ops_configure(holder)) as client:
        actor = await sign_in(client, admin)
        ticket = await _ticket(actor)
        first = await open_sse(holder[0], f"{INCIDENTS}/events?ticket={ticket}")
        await first.close()
        assert first.status == 200
        # 一次性：重用 401
        reused = await client.get(f"{INCIDENTS}/events", params={"ticket": ticket})
        assert reused.status_code == 401
        assert (
            await client.get(f"{INCIDENTS}/events", params={"ticket": "nope"})
        ).status_code == 401

        # Project 的 ticket 不能拿來連維運串流
        project_actor = await sign_in(client, owner)
        project = await make_project(project_actor)
        project_ticket = await project_actor.post(TICKET, {"project_id": project["id"]})
        assert project_ticket.status_code == 200
        wrong_scope = await client.get(
            f"{INCIDENTS}/events", params={"ticket": project_ticket.json()["data"]["ticket"]}
        )
        assert wrong_scope.status_code == 401
        # 沒有 ops.incidents.read 拿不到 ticket
        assert (await project_actor.post(OPS_TICKET, {})).status_code == 403
