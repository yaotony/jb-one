"""runtime 的正式環境（P5-e1 #139，ADR-0020）：schema 與角色拆分、DDL 隔離、依環境的路由、
待簽／outbox／應用健康，以及正式環境的部署規則（只做加法、永不 DROP、沒有空表例外）。

runtime app 用 `httpx.ASGITransport` 直接呼叫；平台資料（應用、版本、正式版本指標）用平台 API 與
superuser 直接寫入。worker 的正式部署流程（備份、服務、健康檢查、自動回復）在
`test_production_deploy.py`。
"""

from __future__ import annotations

import copy
import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import asyncpg
import httpx
import pytest

from app.core.permissions import GENERAL_USER
from tests.application_helpers import dsl_for, make_version
from tests.conftest import AccountFixture, ClientFactory, create_user
from tests.runtime_crud_helpers import valid_work_request
from tests.runtime_helpers import (
    AppFixture,
    RuntimeDb,
    create_app_fixture,
    execute,
    fetch_all,
    internal_headers,
    post_deploy,
    role_url,
    runtime_client,
    runtime_db,
    user_token,
)

pytestmark = pytest.mark.integration

__all__ = ["runtime_db"]


def _plain(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://")


@dataclass
class World:
    db: RuntimeDb
    app: AppFixture
    client: httpx.AsyncClient
    applicant: AccountFixture
    manager: AccountFixture

    @property
    def prod(self) -> str:
        return self.app.production_schema

    @property
    def owner_role(self) -> str:
        return f"app_{self.app.code}_owner"

    async def version(self, dsl: dict[str, Any] | None = None) -> uuid.UUID:
        return await make_version(
            self.db.database_url, self.app.application, dsl=dsl or dsl_for(self.app.code)
        )

    async def deploy(
        self, version_id: uuid.UUID, *, environment: str = "production", dry_run: bool = False
    ) -> dict[str, Any]:
        response = await post_deploy(
            self.client,
            self.app.application_id,
            version_id,
            dry_run=dry_run,
            environment=environment,
        )
        assert response.status_code == 200, response.text
        data: dict[str, Any] = response.json()["data"]
        return data

    async def publish(self, version_id: uuid.UUID) -> None:
        """模擬正式部署成功後的指標切換（worker 的流程在 test_production_deploy.py 測）。"""
        await execute(
            self.db.database_url,
            "UPDATE applications SET current_version_id = $1 WHERE id = $2",
            version_id,
            self.app.application_id,
        )

    async def query(self, sql: str, *args: object) -> list[Any]:
        return await fetch_all(self.db.database_url, sql, *args)

    async def call(
        self,
        who: AccountFixture,
        method: str,
        path: str,
        *,
        body: Any = None,
        params: Any = None,
    ) -> httpx.Response:
        return await self.client.request(
            method, path, headers=user_token(who.id), json=body, params=params
        )


@pytest.fixture
async def world(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory
) -> AsyncIterator[World]:
    url = runtime_db.database_url
    async with make_auth_client() as api_client:
        app = await create_app_fixture(api_client, url)
    applicant = await create_user(url, roles=(GENERAL_USER,))
    manager = await create_user(url, roles=(GENERAL_USER,))
    # 申請人的部門主管（簽核的第一關）
    await execute(
        url,
        "UPDATE departments SET manager_user_id = $1 WHERE id = "
        "(SELECT department_id FROM users WHERE id = $2)",
        manager.id,
        applicant.id,
    )
    async with runtime_client(runtime_db, redis_url) as client:
        yield World(runtime_db, app, client, applicant, manager)


# ---- schema 與角色 ----


async def test_first_production_deploy_creates_owner_and_request_roles(world: World) -> None:
    v1 = await world.version()
    data = await world.deploy(v1)
    assert data["status"] == "applied" and data["environment"] == "production"
    kinds = [op["kind"] for op in data["operations"]]
    assert kinds[:4] == ["create_role", "create_role", "create_schema", "grant_privileges"]
    assert {op["target"] for op in data["operations"] if op["kind"] == "create_role"} == {
        world.owner_role,
        world.prod,
    }

    [schema] = await world.query(
        "SELECT pg_get_userbyid(nspowner) AS owner FROM pg_namespace WHERE nspname = $1",
        world.prod,
    )
    assert schema["owner"] == world.owner_role
    owners = await world.query(
        "SELECT DISTINCT tableowner FROM pg_tables WHERE schemaname = $1", world.prod
    )
    assert {row["tableowner"] for row in owners} == {world.owner_role}
    # 測試環境完全沒被動到
    assert not await world.query("SELECT 1 FROM pg_namespace WHERE nspname = $1", world.app.schema)

    # 成員資格：擁有者只給 runtime_admin SET；請求角色只給 runtime SET（runtime_admin 只有建立者的
    # ADMIN OPTION，不能 SET）；兩個角色都是 NOLOGIN、NOINHERIT
    rows = await world.query(
        "SELECT r.rolname AS role, m.rolname AS member, a.set_option, a.admin_option "
        "FROM pg_auth_members a JOIN pg_roles r ON r.oid = a.roleid "
        "JOIN pg_roles m ON m.oid = a.member WHERE r.rolname = ANY($1::text[])",
        [world.owner_role, world.prod],
    )
    can_set = {(row["role"], row["member"]) for row in rows if row["set_option"]}
    assert can_set == {(world.owner_role, "runtime_admin"), (world.prod, "runtime")}
    roles = await world.query(
        "SELECT rolname, rolcanlogin, rolinherit FROM pg_roles WHERE rolname = ANY($1::text[])",
        [world.owner_role, world.prod],
    )
    assert all(not r["rolcanlogin"] and not r["rolinherit"] for r in roles) and len(roles) == 2


async def test_request_role_cannot_run_ddl_but_can_use_data(world: World) -> None:
    await world.deploy(await world.version())
    conn = await asyncpg.connect(_plain(world.db.runtime_url))
    try:
        statements = (
            f'CREATE TABLE "{world.prod}".evil (id int)',
            f'ALTER TABLE "{world.prod}".work_request ADD COLUMN evil int',
            f'DROP TABLE "{world.prod}".work_request',
            f'CREATE INDEX evil_ix ON "{world.prod}".work_request (title)',
            f'TRUNCATE "{world.prod}".work_request',
            f'INSERT INTO "{world.prod}".schema_meta (app_version_id, version, dsl_version, '  # noqa: S608
            "dsl, physical, runtime_schema_version) "
            "VALUES (gen_random_uuid(), 99, '1.0', '{}', '{}', 2)",
        )
        for sql in statements:
            async with conn.transaction():
                await conn.execute(f'SET LOCAL ROLE "{world.prod}"')
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    await conn.execute(sql)
        # runtime 不能變成擁有者
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await conn.execute(f'SET ROLE "{world.owner_role}"')
        # DML 與讀 schema_meta 可以
        async with conn.transaction():
            await conn.execute(f'SET LOCAL ROLE "{world.prod}"')
            await conn.execute(
                f'INSERT INTO "{world.prod}".work_request (created_by, title) '  # noqa: S608
                "VALUES (gen_random_uuid(), 'x')"
            )
            await conn.execute(f'UPDATE "{world.prod}".work_request SET title = $1', "y")  # noqa: S608
            assert await conn.fetchval(f'SELECT count(*) FROM "{world.prod}".work_request') == 1  # noqa: S608
            assert await conn.fetchval(f'SELECT count(*) FROM "{world.prod}".schema_meta') == 1  # noqa: S608
            await conn.execute(f'DELETE FROM "{world.prod}".work_request')  # noqa: S608
            # bigserial 的表（record_history、outbox）要能 INSERT（sequence 的 USAGE）
            await conn.execute(
                f'INSERT INTO "{world.prod}".outbox (event_type, payload) '  # noqa: S608
                "VALUES ('x', '{}')"
            )
    finally:
        await conn.close()


async def test_production_and_test_schemas_cannot_read_each_other(world: World) -> None:
    version = await world.version()
    await world.deploy(version, environment="test")
    await world.deploy(version)
    conn = await asyncpg.connect(_plain(world.db.runtime_url))
    try:
        for role, other in ((world.prod, world.app.schema), (world.app.schema, world.prod)):
            async with conn.transaction():
                await conn.execute(f'SET LOCAL ROLE "{role}"')
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    await conn.fetch(f'SELECT * FROM "{other}".work_request')  # noqa: S608
    finally:
        await conn.close()

    # api 的連線角色（以非 superuser 的探測角色模擬，同 test_runtime_isolation）讀不到正式 schema
    probe = f"rt_probe_{uuid.uuid4().hex[:10]}"
    password = f"Probe-{uuid.uuid4().hex}"
    await execute(world.db.database_url, f"CREATE ROLE {probe} LOGIN PASSWORD '{password}'")
    try:
        conn = await asyncpg.connect(_plain(role_url(world.db.database_url, probe, password)))
        try:
            for table in ("work_request", "schema_meta", "outbox"):
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    await conn.fetch(f'SELECT * FROM "{world.prod}"."{table}"')  # noqa: S608
            for role in (world.prod, world.owner_role):
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    await conn.execute(f'SET ROLE "{role}"')
        finally:
            await conn.close()
    finally:
        await execute(world.db.database_url, f"DROP ROLE IF EXISTS {probe}")
    [usage] = await world.query(
        "SELECT has_schema_privilege('public', $1, 'USAGE') AS usage", world.prod
    )
    assert usage["usage"] is False


# ---- 依環境的對外 API ----


async def test_routes_serve_each_environment(world: World) -> None:
    code = world.app.code
    v1 = await world.version()
    await make_version(world.db.database_url, world.app.application, as_test_version=True)
    [test_version] = await world.query(
        "SELECT test_version_id FROM applications WHERE id = $1", world.app.application_id
    )
    await world.deploy(test_version["test_version_id"], environment="test")
    await world.deploy(v1)

    # 還沒發布：正式環境 404 APP_NOT_DEPLOYED，測試環境照常
    response = await world.call(world.applicant, "GET", f"/runtime/prod/apps/{code}/manifest")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "APP_NOT_DEPLOYED"
    assert "正式環境" in response.json()["error"]["message"]

    await world.publish(v1)
    world.client._transport.app.state.app_cache.clear()  # type: ignore[attr-defined]
    prod = await world.call(world.applicant, "GET", f"/runtime/prod/apps/{code}/manifest")
    assert prod.status_code == 200, prod.text
    assert prod.json()["data"]["environment"] == "production"
    assert prod.json()["data"]["version"]["id"] == str(v1)
    for path in (f"/runtime/test/apps/{code}/manifest", f"/runtime/apps/{code}/manifest"):
        test = await world.call(world.applicant, "GET", path)
        assert test.status_code == 200, test.text
        assert test.json()["data"]["environment"] == "test"
        assert test.json()["data"]["version"]["id"] == str(test_version["test_version_id"])
    # 舊的 ?env= 仍接受，但必須和路徑一致
    ok = await world.call(
        world.applicant, "GET", f"/runtime/apps/{code}/manifest", params={"env": "test"}
    )
    assert ok.status_code == 200
    mismatch = await world.call(
        world.applicant, "GET", f"/runtime/test/apps/{code}/manifest", params={"env": "production"}
    )
    assert mismatch.status_code == 422

    # 正式環境的記錄寫進 app_<code>，測試環境讀不到
    created = await world.call(
        world.applicant,
        "POST",
        f"/runtime/prod/apps/{code}/entities/work_request/records",
        body=valid_work_request(title="正式環境的需求"),
    )
    assert created.status_code == 201, created.text
    record_id = created.json()["data"]["id"]
    prod_rows = await world.query(f'SELECT id FROM "{world.prod}".work_request')  # noqa: S608
    test_rows = await world.query(f'SELECT id FROM "{world.app.schema}".work_request')  # noqa: S608
    assert [str(r["id"]) for r in prod_rows] == [record_id] and test_rows == []
    listed = await world.call(
        world.applicant, "GET", f"/runtime/test/apps/{code}/entities/work_request/records"
    )
    assert listed.status_code == 200 and listed.json()["data"] == []

    # 送簽：事件（平台 event_outbox，#68）的 environment 是實際環境；主管的待簽依環境分開
    submitted = await world.call(
        world.applicant,
        "POST",
        f"/runtime/prod/apps/{code}/entities/work_request/records/{record_id}/transitions/submit",
        body={},
    )
    assert submitted.status_code == 200, submitted.text
    outbox = await world.query(
        "SELECT event_type, payload FROM event_outbox "
        "WHERE target_flow_id IS NULL AND payload->>'record_id' = $1 ORDER BY occurred_at",
        record_id,
    )
    assert [row["event_type"] for row in outbox] == ["record.created", "approval.submitted"]
    assert {json.loads(row["payload"])["environment"] for row in outbox} == {"production"}
    # 正式 schema 自己的 outbox 表不再寫入（保留為空表，ADR-0021）
    assert await world.query(f'SELECT id FROM "{world.prod}".outbox') == []  # noqa: S608

    inbox_path = f"/runtime/internal/users/{world.manager.id}/inbox"
    prod_inbox = await world.client.get(
        inbox_path, params={"environment": "production"}, headers=internal_headers()
    )
    assert prod_inbox.status_code == 200, prod_inbox.text
    prod_data = prod_inbox.json()["data"]
    assert prod_data["environment"] == "production"
    assert [i["record_id"] for i in prod_data["items"]] == [record_id]
    test_inbox = await world.client.get(inbox_path, headers=internal_headers())
    test_data = test_inbox.json()["data"]
    assert test_data["environment"] == "test"
    assert all(i["record_id"] != record_id for i in test_data["items"])
    app_inbox = await world.call(world.manager, "GET", f"/runtime/prod/apps/{code}/inbox")
    assert [i["record_id"] for i in app_inbox.json()["data"]] == [record_id]
    test_app_inbox = await world.call(world.manager, "GET", f"/runtime/test/apps/{code}/inbox")
    assert test_app_inbox.json()["data"] == []


async def test_app_health_by_environment(world: World) -> None:
    code = world.app.code
    path = f"/runtime/internal/apps/{code}/health"
    before = await world.client.get(
        path, params={"environment": "production"}, headers=internal_headers()
    )
    assert before.status_code == 200, before.text
    assert before.json()["data"]["status"] == "not_deployed"

    v1 = await world.version()
    await world.deploy(v1)
    after = (
        await world.client.get(
            path, params={"environment": "production"}, headers=internal_headers()
        )
    ).json()["data"]
    assert after["status"] == "ok" and after["query_ok"] is True
    assert after["schema_version_id"] == str(v1) and after["version_id"] is None
    test = (await world.client.get(path, headers=internal_headers())).json()["data"]
    assert test["environment"] == "test" and test["status"] == "not_deployed"

    # 請求角色失去 USAGE（權限設定壞掉）→ error
    await execute(
        world.db.database_url, f'REVOKE USAGE ON SCHEMA "{world.prod}" FROM "{world.prod}"'
    )
    broken = (
        await world.client.get(
            path, params={"environment": "production"}, headers=internal_headers()
        )
    ).json()["data"]
    assert broken["status"] == "error" and broken["query_ok"] is False

    missing = await world.client.get(
        "/runtime/internal/apps/no_such_app/health", headers=internal_headers()
    )
    assert missing.status_code == 404
    unauthorized = await world.client.get(path)
    assert unauthorized.status_code == 401


# ---- 正式環境的部署規則（ADR-0020） ----


def _field(dsl: dict[str, Any], code: str) -> dict[str, Any]:
    entity = next(e for e in dsl["entities"] if e["code"] == "work_request")
    field: dict[str, Any] = next(f for f in entity["fields"] if f["code"] == code)
    return field


def _remove_field(dsl: dict[str, Any], code: str) -> None:
    entity = next(e for e in dsl["entities"] if e["code"] == "work_request")
    entity["fields"] = [f for f in entity["fields"] if f["code"] != code]
    for page in dsl["pages"]:
        for key in ("columns", "filters", "search_fields"):
            if key in page:
                page[key] = [c for c in page[key] if c != code]
        for section in page.get("sections", []):
            section["fields"] = [f for f in section["fields"] if f != code]
    for approval in dsl["approvals"]:
        for transition in approval["transitions"]:
            if "fields" in transition:
                transition["fields"] = [f for f in transition["fields"] if f["field"] != code]


async def test_production_blocks_type_change_even_on_empty_table(world: World) -> None:
    base = dsl_for(world.app.code)
    await world.deploy(await world.version(base))
    changed = copy.deepcopy(base)
    _field(changed, "progress")["type"] = "decimal"
    v2 = await world.version(changed)

    # 測試環境：空表可以重建欄位
    await world.deploy(await world.version(base), environment="test")
    assert (await world.deploy(v2, environment="test"))["status"] == "applied"

    # 正式環境：一律擋，建議改用新的欄位代碼（沒有「重設資料」）
    data = await world.deploy(v2)
    assert data["status"] == "rejected"
    [change] = data["destructive"]
    assert (change["field"], change["code"]) == ("progress", "type_changed")
    assert "正式環境" in change["suggestion"] and "重設測試資料" not in change["suggestion"]
    meta = await world.query(f'SELECT version FROM "{world.prod}".schema_meta')  # noqa: S608
    assert len(meta) == 1


async def test_production_blocks_required_and_unique_added(world: World) -> None:
    base = dsl_for(world.app.code)
    await world.deploy(await world.version(base))
    required = copy.deepcopy(base)
    _field(required, "expected_date")["required"] = True
    data = await world.deploy(await world.version(required))
    assert data["status"] == "rejected"
    assert [(d["field"], d["code"]) for d in data["destructive"]] == [
        ("expected_date", "required_added")
    ]
    unique = copy.deepcopy(base)
    _field(unique, "title")["unique"] = True
    data = await world.deploy(await world.version(unique))
    assert data["status"] == "rejected"
    assert [(d["field"], d["code"]) for d in data["destructive"]] == [("title", "unique_added")]


async def test_production_retains_removed_fields_options_and_states(world: World) -> None:
    base = dsl_for(world.app.code)
    await world.deploy(await world.version(base))
    await execute(
        world.db.database_url,
        f'INSERT INTO "{world.prod}".work_request (created_by, title, test_notes, category) '  # noqa: S608
        "VALUES (gen_random_uuid(), 'x', '測試紀錄', 'report')",
    )
    v2_dsl = copy.deepcopy(base)
    _remove_field(v2_dsl, "test_notes")
    category = _field(v2_dsl, "category")
    category["options"] = [o for o in category["options"] if o["value"] != "report"]
    data = await world.deploy(await world.version(v2_dsl))
    assert data["status"] == "applied", data
    retained = {(r["entity"], r["field"]) for r in data["retained"]}
    assert ("work_request", "test_notes") in retained
    assert ("work_request", "category") in retained
    assert not [op for op in data["operations"] if "DROP" in op["sql"] and "INDEX" not in op["sql"]]
    columns = await world.query(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = $1 AND table_name = 'work_request'",
        world.prod,
    )
    assert "test_notes" in {row["column_name"] for row in columns}
    [row] = await world.query(f'SELECT test_notes FROM "{world.prod}".work_request')  # noqa: S608
    assert row["test_notes"] == "測試紀錄"


async def test_production_rollback_and_dry_run(world: World) -> None:
    base = dsl_for(world.app.code)
    v1 = await world.version(base)
    await world.deploy(v1)
    v2_dsl = copy.deepcopy(base)
    entity = next(e for e in v2_dsl["entities"] if e["code"] == "work_request")
    entity["fields"].append({"code": "remark", "name": "備註", "type": "string"})
    v2 = await world.version(v2_dsl)

    # dry-run：只規劃，不套用
    planned = await world.deploy(v2, dry_run=True)
    assert planned["status"] == "planned" and planned["environment"] == "production"
    assert any(op["kind"] == "add_column" for op in planned["operations"])
    meta = await world.query(f'SELECT version FROM "{world.prod}".schema_meta')  # noqa: S608
    assert len(meta) == 1

    assert (await world.deploy(v2))["status"] == "applied"
    # 切回 v1：新增的欄位保留（資料不動）
    back = await world.deploy(v1)
    assert back["status"] == "applied" and back["is_rollback"] is True
    assert ("work_request", "remark") in {(r["entity"], r["field"]) for r in back["retained"]}

    # 型別不同的版本：切回時照往前部署的規則擋下（正式環境不看是不是空表）
    v3_dsl = copy.deepcopy(v2_dsl)
    _field(v3_dsl, "remark")["type"] = "text"
    v3 = await world.version(v3_dsl)
    blocked = await world.deploy(v3)
    assert blocked["status"] == "rejected"
    assert blocked["destructive"][0]["code"] == "type_changed"
