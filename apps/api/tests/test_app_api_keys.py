"""應用對外 API 金鑰（P6-d2 #67）整合測試：平台端點（建立、列表、撤銷、呼叫紀錄、可核發權限碼、
OpenAPI、權限矩陣、稽核）與 runtime 的金鑰認證（有效、撤銷、過期、錯環境、權限碼、429、呼叫紀錄、
建立者停用）、資料庫權限，以及呼叫紀錄的保留期限清除。

runtime app 用 `httpx.ASGITransport` 直接呼叫（不跑 lifespan），呼叫紀錄用
`app.state.api_call_log.flush()` 手動寫入。
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.permissions import AUDITOR, GENERAL_USER, IT_ADMIN
from app.services.app_api_keys import purge_expired_calls
from tests.application_helpers import make_version
from tests.conftest import ClientFactory, create_user
from tests.project_helpers import Actor, add_member, sign_in
from tests.runtime_crud_helpers import crud_dsl, deploy_crud, valid_work_request
from tests.runtime_helpers import (
    AppFixture,
    RuntimeDb,
    create_app_fixture,
    dispose_runtime_app,
    execute,
    fetch_all,
    make_runtime_app,
    post_deploy,
    runtime_db,
    user_token,
)

pytestmark = pytest.mark.integration

__all__ = ["runtime_db"]

KEY_RE = re.compile(r"^jbk_(test|prod)_[A-Za-z0-9_-]{43}$")


@dataclass
class World:
    db: RuntimeDb
    app: AppFixture
    api: httpx.AsyncClient
    owner: Actor
    runtime: FastAPI
    rt: httpx.AsyncClient

    def keys_path(self) -> str:
        return f"/api/v1/applications/{self.app.application_id}/api-keys"

    def records(self, entity: str = "work_request", env: str = "test") -> str:
        prefix = "prod" if env == "production" else "test"
        return f"/runtime/{prefix}/apps/{self.app.code}/entities/{entity}/records"

    async def create_key(self, actor: Actor | None = None, **body: Any) -> httpx.Response:
        payload: dict[str, Any] = {
            "environment": "test",
            "name": "ERP 同步",
            "permissions": ["work_request:read", "work_request:create"],
        }
        payload.update(body)
        return await (actor or self.owner).post(self.keys_path(), payload)

    async def new_key(self, **body: Any) -> tuple[dict[str, Any], str]:
        response = await self.create_key(**body)
        assert response.status_code == 201, response.text
        data = response.json()["data"]
        return data["key"], data["secret"]

    async def call(
        self, secret: str, method: str, path: str, *, body: Any = None
    ) -> httpx.Response:
        return await self.rt.request(
            method, path, headers={"Authorization": f"Bearer {secret}"}, json=body
        )

    async def query(self, sql: str, *args: object) -> list[asyncpg.Record]:
        return await fetch_all(self.db.database_url, sql, *args)

    async def publish_production(self) -> None:
        version_id = await make_version(
            self.db.database_url, self.app.application, dsl=crud_dsl(self.app.code)
        )
        response = await post_deploy(
            self.rt, self.app.application_id, version_id, environment="production"
        )
        assert response.status_code == 200, response.text
        await execute(
            self.db.database_url,
            "UPDATE applications SET current_version_id = $1 WHERE id = $2",
            version_id,
            self.app.application_id,
        )


@pytest.fixture
async def world(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory
) -> AsyncIterator[World]:
    runtime = make_runtime_app(runtime_db, redis_url)
    transport = httpx.ASGITransport(app=runtime, raise_app_exceptions=False)
    try:
        async with (
            make_auth_client() as api,
            httpx.AsyncClient(transport=transport, base_url="http://runtime") as rt,
        ):
            app = await create_app_fixture(api, runtime_db.database_url)
            await deploy_crud(rt, runtime_db, app, crud_dsl(app.code))
            yield World(runtime_db, app, api, app.owner, runtime, rt)
    finally:
        await dispose_runtime_app(runtime)


async def _actor(world: World, *roles: str) -> Actor:
    account = await create_user(world.db.database_url, roles=roles or (GENERAL_USER,))
    return await sign_in(world.api, account)


# ---- 平台端點 ----


async def test_create_shows_secret_once_and_stores_only_hash(world: World) -> None:
    key, secret = await world.new_key(rate_limit_per_minute=120)

    assert KEY_RE.fullmatch(secret) and secret.startswith("jbk_test_")
    assert key["key_prefix"] == secret[:17]
    assert key["status"] == "active"
    assert key["permissions"] == ["work_request:read", "work_request:create"]
    assert key["rate_limit_per_minute"] == 120
    assert key["created_by"]["id"] == str(world.owner.id)

    [row] = await world.query("SELECT * FROM app_api_keys WHERE id = $1", uuid.UUID(key["id"]))
    assert row["key_hash"] == hashlib.sha256(secret.encode()).hexdigest()
    assert secret not in json.dumps({k: str(v) for k, v in dict(row).items()})

    listed = await world.owner.get(world.keys_path())
    assert listed.status_code == 200, listed.text
    assert [item["id"] for item in listed.json()["data"]] == [key["id"]]
    assert secret not in listed.text and "key_hash" not in listed.text

    [audit] = await world.query(
        "SELECT * FROM audit_logs WHERE action = 'api_key.created' AND resource_id = $1", key["id"]
    )
    assert audit["user_id"] == world.owner.id
    details = (
        json.loads(audit["details"]) if isinstance(audit["details"], str) else audit["details"]
    )
    assert details["key_prefix"] == key["key_prefix"]
    assert secret not in json.dumps(details)


async def test_create_validation(world: World) -> None:
    not_deployed = await world.create_key(environment="production")
    assert not_deployed.status_code == 409
    assert not_deployed.json()["error"]["code"] == "APP_NOT_DEPLOYED"

    bad = await world.create_key(
        permissions=["work_request:write", "memo:update", "asset:update", "work_request:read"],
        expires_at=(datetime.now(UTC) - timedelta(days=1)).isoformat(),
    )
    assert bad.status_code == 422, bad.text
    details = {(d["field"], d["code"]) for d in bad.json()["error"]["details"]}
    assert details == {
        ("permissions[0]", "invalid_format"),
        ("permissions[1]", "not_available"),  # memo 沒有任何角色有 update
        ("permissions[2]", "requires_read"),
        ("expires_at", "in_past"),
    }

    too_fast = await world.create_key(rate_limit_per_minute=5000)
    assert too_fast.status_code == 422
    empty = await world.create_key(permissions=[])
    assert empty.status_code == 422


async def test_permission_options(world: World) -> None:
    response = await world.owner.get(
        f"/api/v1/applications/{world.app.application_id}/api-permissions", environment="test"
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    codes = [o["code"] for o in data["options"]]
    assert codes[:4] == ["work_request:read", "work_request:create", "work_request:update",
                         "work_request:delete"]  # fmt: skip
    assert "memo:update" not in codes and "memo:delete" in codes
    assert data["version"] is not None

    production = await world.owner.get(
        f"/api/v1/applications/{world.app.application_id}/api-permissions",
        environment="production",
    )
    assert production.json()["data"] == {
        "environment": "production",
        "version": None,
        "options": [],
    }


async def test_permission_matrix(world: World) -> None:
    key, _ = await world.new_key()
    base = f"/api/v1/applications/{world.app.application_id}"
    member = await _actor(world)
    await add_member(world.owner, world.app.project["id"], member.account)
    auditor = await _actor(world, AUDITOR)
    it_admin = await _actor(world, IT_ADMIN)
    outsider = await _actor(world)

    for actor in (member, auditor):
        assert (await world.create_key(actor)).status_code == 403
        assert (await actor.get(world.keys_path())).status_code == 403
        assert (await actor.get(f"{base}/api-calls")).status_code == 403
        assert (await actor.get(f"{base}/api-permissions")).status_code == 403
        assert (await actor.post(f"{world.keys_path()}/{key['id']}/revoke", {})).status_code == 403
        # 看得到應用的人都能看 OpenAPI
        assert (await actor.get(f"{base}/openapi.json", environment="test")).status_code == 200

    assert (await world.create_key(outsider)).status_code == 404
    assert (await outsider.get(f"{base}/openapi.json")).status_code == 404

    created = await world.create_key(it_admin)
    assert created.status_code == 201, created.text
    revoked = await it_admin.post(f"{world.keys_path()}/{key['id']}/revoke", {})
    assert revoked.status_code == 200, revoked.text


async def test_revoke(world: World) -> None:
    key, secret = await world.new_key()
    path = f"{world.keys_path()}/{key['id']}/revoke"

    response = await world.owner.post(path, {})
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["status"] == "revoked"
    assert data["revoked_by"]["id"] == str(world.owner.id)
    assert (await world.owner.post(path, {})).status_code == 409
    assert (
        await world.owner.post(f"{world.keys_path()}/{uuid.uuid4()}/revoke", {})
    ).status_code == 404

    [audit] = await world.query(
        "SELECT * FROM audit_logs WHERE action = 'api_key.revoked' AND resource_id = $1", key["id"]
    )
    assert audit["user_id"] == world.owner.id

    denied = await world.call(secret, "GET", world.records())
    assert denied.status_code == 401
    assert denied.json()["error"]["message"] == "API 金鑰已撤銷"


async def test_openapi_document(world: World) -> None:
    base = f"/api/v1/applications/{world.app.application_id}/openapi.json"
    response = await world.owner.get(base, environment="test")
    assert response.status_code == 200, response.text
    document = response.json()["data"]
    assert document["openapi"] == "3.1.0"
    assert document["servers"][0]["url"] == f"/runtime/test/apps/{world.app.code}"
    assert "/entities/work_request/records" in document["paths"]
    assert "/entities/asset/records/{record_id}" in document["paths"]
    memo = document["paths"]["/entities/memo/records/{record_id}"]
    assert "delete" in memo and "patch" not in memo

    missing = await world.owner.get(base, environment="production")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "APP_NOT_DEPLOYED"


# ---- runtime 的金鑰認證 ----


async def test_runtime_key_reads_and_writes_as_issuer(world: World) -> None:
    _, secret = await world.new_key()

    created = await world.call(secret, "POST", world.records(), body=valid_work_request())
    assert created.status_code == 201, created.text
    record = created.json()["data"]
    assert record["values"]["created_by"] == str(world.owner.id)

    listed = await world.call(secret, "GET", world.records())
    assert listed.status_code == 200, listed.text
    assert record["id"] in {r["id"] for r in listed.json()["data"]}
    # 用使用者 token 建的記錄（不是金鑰建立者的）也看得到：金鑰是 all 範圍
    other = await create_user(world.db.database_url, roles=(GENERAL_USER,))
    by_user = await world.rt.post(
        world.records(), headers=user_token(other.id), json=valid_work_request(title="別人的")
    )
    assert by_user.status_code == 201, by_user.text
    listed = await world.call(secret, "GET", world.records())
    assert by_user.json()["data"]["id"] in {r["id"] for r in listed.json()["data"]}

    history = await world.call(secret, "GET", f"{world.records()}/{record['id']}/history")
    assert history.status_code == 200, history.text
    [entry] = history.json()["data"]
    assert entry["actor"]["id"] == str(world.owner.id)
    assert "API 金鑰「ERP 同步」" in entry["comment"]


async def test_runtime_key_permission_codes(world: World) -> None:
    _, secret = await world.new_key(permissions=["work_request:read"])
    record = await world.call(secret, "GET", world.records())
    assert record.status_code == 200

    create = await world.call(secret, "POST", world.records(), body=valid_work_request())
    assert create.status_code == 403
    assert create.json()["error"]["code"] == "FORBIDDEN"
    assert (await world.call(secret, "GET", world.records("asset"))).status_code == 403
    assert (await world.call(secret, "GET", world.records("nothing"))).status_code == 404
    # 金鑰只能呼叫資料 API
    manifest = await world.call(secret, "GET", f"/runtime/test/apps/{world.app.code}/manifest")
    assert manifest.status_code == 401


async def test_runtime_key_rejections(world: World) -> None:
    _, secret = await world.new_key()
    path = world.records()

    unknown = await world.call("jbk_test_" + "A" * 43, "GET", path)
    assert unknown.status_code == 401
    assert unknown.json()["error"]["message"] == "API 金鑰無效"
    assert unknown.headers["WWW-Authenticate"] == "Bearer"

    wrong_env = await world.call(secret, "GET", world.records(env="production"))
    assert wrong_env.status_code == 401
    assert wrong_env.json()["error"]["message"] == "這把 API 金鑰不能用在這個環境"

    other_app = await world.call(secret, "GET", path.replace(world.app.code, "rtnotthisapp1"))
    assert other_app.status_code == 401

    await execute(
        world.db.database_url,
        "UPDATE app_api_keys SET expires_at = now() - interval '1 minute' WHERE key_prefix = $1",
        secret[:17],
    )
    expired = await world.call(secret, "GET", path)
    assert expired.status_code == 401
    assert expired.json()["error"]["message"] == "API 金鑰已過期"


async def test_production_key_only_for_production(world: World) -> None:
    await world.publish_production()
    _, secret = await world.new_key(environment="production")
    assert secret.startswith("jbk_prod_")

    assert (await world.call(secret, "GET", world.records(env="production"))).status_code == 200
    assert (await world.call(secret, "GET", world.records(env="test"))).status_code == 401
    legacy = f"/runtime/apps/{world.app.code}/entities/work_request/records"
    assert (await world.call(secret, "GET", legacy)).status_code == 401


async def test_rate_limit_returns_429_with_retry_after(world: World) -> None:
    _, secret = await world.new_key(rate_limit_per_minute=2)
    statuses = [(await world.call(secret, "GET", world.records())).status_code for _ in range(2)]
    assert statuses == [200, 200]

    limited = await world.call(secret, "GET", world.records())
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "RATE_LIMITED"
    assert 1 <= int(limited.headers["Retry-After"]) <= 60
    assert limited.headers["X-RateLimit-Limit"] == "2"
    assert limited.headers["X-RateLimit-Remaining"] == "0"


async def test_issuer_deactivated_returns_401(world: World) -> None:
    _, secret = await world.new_key()
    await execute(
        world.db.database_url, "UPDATE users SET status = 'inactive' WHERE id = $1", world.owner.id
    )
    response = await world.call(secret, "GET", world.records())
    assert response.status_code == 401
    assert "已停用" in response.json()["error"]["message"]


# ---- 呼叫紀錄 ----


async def test_call_log_written_and_listed(world: World) -> None:
    key, secret = await world.new_key()
    ok = await world.rt.get(
        world.records(),
        headers={"Authorization": f"Bearer {secret}", "X-Request-ID": "req-api-key-1"},
        params={"page_size": "5"},
    )
    assert ok.status_code == 200
    assert (await world.call(secret, "GET", world.records("asset"))).status_code == 403
    assert (await world.call("jbk_test_" + "B" * 43, "GET", world.records())).status_code == 401
    assert (
        await world.rt.get(world.records(), headers=user_token(world.owner.id))
    ).status_code == 200

    log = world.runtime.state.api_call_log
    assert await log.flush() == 2  # 查不到的金鑰與使用者 token 都不記

    rows = await world.query(
        "SELECT * FROM app_api_calls WHERE key_id = $1 ORDER BY occurred_at", uuid.UUID(key["id"])
    )
    assert [(r["method"], r["status"]) for r in rows] == [("GET", 200), ("GET", 403)]
    assert rows[0]["path"] == world.records()  # 不含 query string
    assert rows[0]["request_id"] == "req-api-key-1"
    assert rows[0]["application_id"] == world.app.application_id
    assert rows[0]["environment"] == "test"
    assert rows[0]["duration_ms"] >= 0
    [used] = await world.query(
        "SELECT last_used_at FROM app_api_keys WHERE id = $1", uuid.UUID(key["id"])
    )
    assert used["last_used_at"] is not None

    # 撤銷後的呼叫也記（401），但不更新 last_used_at
    await world.owner.post(f"{world.keys_path()}/{key['id']}/revoke", {})
    assert (await world.call(secret, "GET", world.records())).status_code == 401
    assert await log.flush() == 1

    base = f"/api/v1/applications/{world.app.application_id}/api-calls"
    listed = await world.owner.get(base, key_id=key["id"], page_size=2)
    assert listed.status_code == 200, listed.text
    body = listed.json()
    assert body["meta"]["total"] == 3
    assert [c["status"] for c in body["data"]] == [401, 403]  # 新到舊
    assert body["data"][0]["key"]["key_prefix"] == key["key_prefix"]

    errors = await world.owner.get(base, status_class="4xx", environment="test")
    assert {c["status"] for c in errors.json()["data"]} == {401, 403}
    exact = await world.owner.get(base, status=200)
    assert [c["status"] for c in exact.json()["data"]] == [200]
    later = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    empty = await world.owner.get(base, **{"from": later})
    assert empty.json()["meta"]["total"] == 0
    bad_range = await world.owner.get(base, **{"from": later, "to": "2020-01-01T00:00:00Z"})
    assert bad_range.status_code == 422


async def test_runtime_db_privileges(world: World) -> None:
    conn = await asyncpg.connect(
        world.db.runtime_url.replace("postgresql+asyncpg://", "postgresql://")
    )
    try:
        for sql in (
            "SELECT id FROM app_api_calls LIMIT 1",
            "UPDATE app_api_keys SET revoked_at = now()",
            "UPDATE app_api_keys SET permissions = '[]'::jsonb",
            "DELETE FROM app_api_calls",
            "INSERT INTO app_api_keys (application_id, environment, name, key_prefix, key_hash) "
            "VALUES (gen_random_uuid(), 'test', 'x', 'x', repeat('a', 64))",
        ):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.execute(sql)
        # 認證查詢需要的欄位與 last_used_at 的更新可以
        await conn.fetch("SELECT id, key_hash, permissions, revoked_at FROM app_api_keys LIMIT 1")
        await conn.execute("UPDATE app_api_keys SET last_used_at = now() WHERE id IS NULL")
    finally:
        await conn.close()


async def test_purge_expired_calls(world: World) -> None:
    key, _ = await world.new_key()
    key_id = uuid.UUID(key["id"])
    for age_days in (100, 95, 1):
        await execute(
            world.db.database_url,
            "INSERT INTO app_api_calls (key_id, application_id, environment, occurred_at, method, "
            "path, status, duration_ms) VALUES ($1, $2, 'test', now() - make_interval(days => $3), "
            "'GET', '/x', 200, 1)",
            key_id,
            world.app.application_id,
            age_days,
        )
    engine = create_async_engine(world.db.database_url)
    try:
        async with AsyncSession(engine) as session:
            assert await purge_expired_calls(session, retention_days=90, batch_size=1) == 2
    finally:
        await engine.dispose()
    rows = await world.query("SELECT occurred_at FROM app_api_calls WHERE key_id = $1", key_id)
    assert len(rows) == 1
