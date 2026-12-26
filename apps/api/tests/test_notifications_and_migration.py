"""平台內通知 API 與 migration 0014（#48；原 0009，Phase 7 整合時重編）。"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import asyncpg
import pytest

from app.core.permissions import GENERAL_USER, IT_ADMIN
from tests.conftest import ClientFactory, alembic_args, create_user
from tests.incident_helpers import (
    NOTIFICATIONS,
    alert,
    ops_configure,
    post_alerts,
    reset_ops,
    unique_target,
)
from tests.project_helpers import sign_in
from tests.test_agents_migration_seed import _execute, _fetch, _ok, _tables, scratch_database

pytestmark = pytest.mark.integration

__all__ = ["scratch_database"]


@pytest.fixture
async def db(migrated_database: str) -> AsyncIterator[str]:
    await reset_ops(migrated_database)
    yield migrated_database
    await reset_ops(migrated_database)


async def test_notifications_list_read_and_read_all(
    db: str, make_auth_client: ClientFactory
) -> None:
    admin = await create_user(db, roles=(IT_ADMIN,))
    other = await create_user(db, roles=(IT_ADMIN,))
    member = await create_user(db, roles=(GENERAL_USER,))
    async with make_auth_client(configure=ops_configure()) as client:
        await post_alerts(
            client,
            alert("service_unhealthy", target=unique_target()),
            alert("disk_usage", target=unique_target()),
        )
        actor = await sign_in(client, admin)
        listed = await actor.get(NOTIFICATIONS)
        assert listed.status_code == 200
        items = listed.json()["data"]
        assert len(items) == 2
        assert {i["severity"] for i in items} == {"critical", "high"}
        assert listed.json()["meta"]["unread"] == 2
        assert all(i["read_at"] is None and i["resource_type"] == "incident" for i in items)

        first = items[0]["id"]
        read = await actor.post(f"{NOTIFICATIONS}/{first}/read", {})
        assert read.status_code == 200 and read.json()["data"]["read_at"] is not None
        unread = await actor.get(NOTIFICATIONS, unread_only="true")
        assert [i["id"] for i in unread.json()["data"]] == [items[1]["id"]]
        assert unread.json()["meta"]["unread"] == 1

        # 別人的通知看不到也改不到
        other_actor = await sign_in(client, other)
        assert (await other_actor.post(f"{NOTIFICATIONS}/{first}/read", {})).status_code == 404
        assert (
            await other_actor.post(f"{NOTIFICATIONS}/{uuid.uuid4()}/read", {})
        ).status_code == 404

        actor = await sign_in(client, admin)
        all_read = await actor.post(f"{NOTIFICATIONS}/read-all", {})
        assert all_read.json()["data"] == {"updated": 1}
        assert (await actor.get(NOTIFICATIONS)).json()["meta"]["unread"] == 0

        # 沒有 ops.incidents.manage 的人收不到異常通知
        member_actor = await sign_in(client, member)
        empty = await member_actor.get(NOTIFICATIONS)
        assert empty.json()["data"] == [] and empty.json()["meta"]["total"] == 0


async def test_migration_0014_upgrades_and_downgrades(scratch_database: str) -> None:
    url = scratch_database
    new_tables = {"incidents", "incident_events", "alert_rules", "notifications"}
    _ok(alembic_args("upgrade", "0013"), url)
    assert not (new_tables & await _tables(url))
    _ok(alembic_args("upgrade", "head"), url)
    assert new_tables <= await _tables(url)

    base = (
        "INSERT INTO incidents (rule_code, fingerprint, severity, source, title, first_seen,"
        " last_seen, status) VALUES ('r', 'r:{fp}', 'high', 'internal', 't', now(), now(), '{st}')"
    )
    await _execute(url, base.format(fp="x", st="open"))
    with pytest.raises(asyncpg.UniqueViolationError):
        await _execute(url, base.format(fp="x", st="acknowledged"))  # 同指紋只能一筆未關閉
    await _execute(url, base.format(fp="x", st="resolved"))
    [row] = await _fetch(url, "SELECT occurrence_count, target FROM incidents WHERE status='open'")
    assert (row["occurrence_count"], row["target"]) == (1, "")
    for bad in (
        base.replace("'high'", "'urgent'").format(fp="a", st="open"),
        base.format(fp="b", st="closed"),
        base.replace("'internal'", "'email'").format(fp="c", st="open"),
        "INSERT INTO alert_rules (code, severity, description) VALUES ('x', 'nope', 'd')",
        "INSERT INTO incident_events (incident_id, type, actor)"
        " SELECT id, 'gossip', 'system' FROM incidents LIMIT 1",
        "INSERT INTO incident_events (incident_id, type, actor)"
        " SELECT id, 'note', 'robot' FROM incidents LIMIT 1",
    ):
        with pytest.raises(asyncpg.CheckViolationError):
            await _execute(url, bad)

    _ok(alembic_args("downgrade", "0013"), url)
    assert not (new_tables & await _tables(url))
    _ok(alembic_args("upgrade", "head"), url)
