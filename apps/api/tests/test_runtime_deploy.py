"""runtime 部署（#82）：用範例 DSL 經內部介面部署，檢查資料表、系統欄位、固定表與 schema_meta，
同版重跑、加欄位／實體／索引、破壞性變更被擋、dry_run、重設後套用、切回舊版。

runtime app 用 `httpx.ASGITransport` 直接呼叫；平台資料（Application、版本）用平台 API 與
`make_version` 準備，資料表的資料用 superuser 直接寫入與查詢。
"""

from __future__ import annotations

import copy
import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx
import pytest

from tests.application_helpers import dsl_for, make_version
from tests.conftest import ClientFactory
from tests.runtime_helpers import (
    AppFixture,
    RuntimeDb,
    create_app_fixture,
    execute,
    fetch_all,
    internal_headers,
    runtime_client,
    runtime_db,
)

pytestmark = pytest.mark.integration

__all__ = ["runtime_db"]

FIXED_TABLES = {
    "schema_meta",
    "approval_instances",
    "approval_steps",
    "record_history",
    "outbox",
}
DEPLOYMENTS = "/runtime/internal/deployments"


@dataclass
class World:
    db: RuntimeDb
    app: AppFixture
    client: httpx.AsyncClient

    @property
    def dsl(self) -> dict[str, Any]:
        return dsl_for(self.app.code)

    async def version(self, dsl: dict[str, Any]) -> uuid.UUID:
        return await make_version(self.db.database_url, self.app.application, dsl=dsl)

    async def deploy(self, version_id: uuid.UUID, *, dry_run: bool = False) -> dict[str, Any]:
        response = await self.client.post(
            DEPLOYMENTS,
            headers=internal_headers(),
            json={
                "application_id": str(self.app.application_id),
                "app_version_id": str(version_id),
                "dry_run": dry_run,
            },
        )
        assert response.status_code == 200, response.text
        data: dict[str, Any] = response.json()["data"]
        return data

    async def query(self, sql: str, *args: object) -> list[Any]:
        return await fetch_all(self.db.database_url, sql, *args)

    async def tables(self) -> set[str]:
        rows = await self.query(
            "SELECT tablename FROM pg_tables WHERE schemaname = $1", self.app.schema
        )
        return {row["tablename"] for row in rows}

    async def meta_rows(self) -> list[Any]:
        return await self.query(
            f'SELECT * FROM "{self.app.schema}".schema_meta ORDER BY id'  # noqa: S608
        )

    async def insert_requests(self, count: int) -> None:
        await execute(
            self.db.database_url,
            f'INSERT INTO "{self.app.schema}".work_request (created_by, title) '  # noqa: S608
            "SELECT gen_random_uuid(), 'r' || g FROM generate_series(1, $1) g",
            count,
        )

    async def count(self, table: str) -> int:
        [row] = await self.query(f'SELECT count(*) AS n FROM "{self.app.schema}"."{table}"')  # noqa: S608
        return int(row["n"])

    async def column_type(self, table: str, column: str) -> str | None:
        rows = await self.query(
            "SELECT data_type, character_maximum_length FROM information_schema.columns "
            "WHERE table_schema = $1 AND table_name = $2 AND column_name = $3",
            self.app.schema,
            table,
            column,
        )
        if not rows:
            return None
        row = rows[0]
        length = f"({row['character_maximum_length']})" if row["character_maximum_length"] else ""
        return f"{row['data_type']}{length}"


@pytest.fixture
async def world(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory
) -> AsyncIterator[World]:
    async with make_auth_client() as api_client:
        app = await create_app_fixture(api_client, runtime_db.database_url)
    async with runtime_client(runtime_db, redis_url) as client:
        yield World(runtime_db, app, client)


def entity_of(dsl: dict[str, Any], code: str) -> dict[str, Any]:
    entity: dict[str, Any] = next(e for e in dsl["entities"] if e["code"] == code)
    return entity


def field_of(dsl: dict[str, Any], entity: str, code: str) -> dict[str, Any]:
    field: dict[str, Any] = next(f for f in entity_of(dsl, entity)["fields"] if f["code"] == code)
    return field


def dsl_v2(dsl: dict[str, Any]) -> dict[str, Any]:
    """v1 加一個欄位、一個索引與一個新實體。"""
    dsl = copy.deepcopy(dsl)
    work_request = entity_of(dsl, "work_request")
    work_request["fields"].append({"code": "remark", "name": "備註", "type": "string"})
    work_request["indexes"].append({"fields": ["priority"]})
    dsl["entities"].append(
        {
            "code": "attachment_note",
            "name": "附註",
            "fields": [
                {"code": "title", "name": "標題", "type": "string", "max_length": 80},
                {
                    "code": "work_request",
                    "name": "需求單",
                    "type": "reference",
                    "entity": "work_request",
                },
            ],
        }
    )
    return dsl


async def test_first_deploy_creates_schema_tables_and_metadata(world: World) -> None:
    version_id = await world.version(world.dsl)
    result = await world.deploy(version_id)

    assert result["status"] == "applied"
    assert result["from_app_version_id"] is None and result["is_rollback"] is False
    kinds = [op["kind"] for op in result["operations"]]
    assert kinds[:2] == ["create_role", "create_schema"]
    assert kinds.count("create_fixed_table") == 5 and kinds.count("create_table") == 1
    assert result["applied_at"] is not None

    assert await world.tables() == FIXED_TABLES | {"work_request"}
    # 表的擁有者是應用角色（同時也是 schema 的擁有者）
    owners = await world.query(
        "SELECT DISTINCT tableowner FROM pg_tables WHERE schemaname = $1", world.app.schema
    )
    assert [row["tableowner"] for row in owners] == [world.app.schema]
    # 系統欄位
    assert await world.column_type("work_request", "id") == "uuid"
    assert await world.column_type("work_request", "created_by") == "uuid"
    assert await world.column_type("work_request", "created_department_id") == "uuid"
    assert await world.column_type("work_request", "created_at") == "timestamp with time zone"
    assert await world.column_type("work_request", "updated_at") == "timestamp with time zone"
    assert await world.column_type("work_request", "deleted_at") == "timestamp with time zone"
    assert await world.column_type("work_request", "state") == "character varying(48)"
    # 自訂欄位的型別對應
    assert await world.column_type("work_request", "title") == "character varying(200)"
    assert await world.column_type("work_request", "description") == "text"
    assert await world.column_type("work_request", "estimated_hours") == "numeric"
    assert await world.column_type("work_request", "progress") == "bigint"
    assert await world.column_type("work_request", "expected_date") == "date"
    assert await world.column_type("work_request", "closed_at") == "timestamp with time zone"
    assert await world.column_type("work_request", "assignee") == "uuid"
    assert await world.column_type("work_request", "category") == "character varying(100)"
    # schema_meta 一列，記錄版本、DSL、physical 與執行過的 SQL
    [meta] = await world.meta_rows()
    assert meta["app_version_id"] == version_id and meta["version"] == 1
    assert meta["dsl_version"] == "1.0" and meta["runtime_schema_version"] == 1
    assert meta["deployment_id"] is None
    assert json.loads(meta["ddl"]) == [op["sql"] for op in result["operations"]]
    assert set(json.loads(meta["physical"])["tables"]) == {"work_request"}


async def test_same_version_again_is_noop(world: World) -> None:
    version_id = await world.version(world.dsl)
    assert (await world.deploy(version_id))["status"] == "applied"

    again = await world.deploy(version_id)

    assert again["status"] == "noop"
    assert again["operations"] == [] and again["from_app_version_id"] == str(version_id)
    assert len(await world.meta_rows()) == 1


async def test_v2_adds_field_entity_and_index_and_keeps_old_data(world: World) -> None:
    await world.deploy(await world.version(world.dsl))
    await world.insert_requests(3)

    v2 = await world.version(dsl_v2(world.dsl))
    result = await world.deploy(v2)

    assert result["status"] == "applied"
    kinds = {op["kind"] for op in result["operations"]}
    assert {"add_column", "create_table", "create_index"} <= kinds
    targets = {op["target"] for op in result["operations"]}
    assert "work_request.remark" in targets and "attachment_note" in targets
    assert result["destructive"] == []
    assert await world.count("work_request") == 3
    assert await world.column_type("work_request", "remark") == "character varying(255)"
    assert "attachment_note" in await world.tables()
    assert [row["version"] for row in await world.meta_rows()] == [1, 2]


async def test_v2_type_change_with_data_is_rejected_and_nothing_changes(world: World) -> None:
    await world.deploy(await world.version(world.dsl))
    await world.insert_requests(2)
    changed = world.dsl
    description = field_of(changed, "work_request", "description")
    description["type"] = "string"
    description["max_length"] = 500

    result = await world.deploy(await world.version(changed))

    assert result["status"] == "rejected"
    [change] = result["destructive"]
    assert (change["entity"], change["field"], change["code"]) == (
        "work_request",
        "description",
        "type_changed",
    )
    assert "work_request.description" in change["message"] and change["suggestion"]
    assert len(await world.meta_rows()) == 1
    assert await world.column_type("work_request", "description") == "text"


async def test_dry_run_changes_nothing(world: World) -> None:
    version_id = await world.version(world.dsl)

    planned = await world.deploy(version_id, dry_run=True)

    assert planned["status"] == "planned" and planned["applied_at"] is None
    assert planned["operations"]
    assert (
        await world.query("SELECT 1 FROM pg_namespace WHERE nspname = $1", world.app.schema) == []
    )
    assert await world.query("SELECT 1 FROM pg_roles WHERE rolname = $1", world.app.schema) == []

    # 已部署之後的 dry_run 也不改任何東西
    await world.deploy(version_id)
    v2 = await world.version(dsl_v2(world.dsl))
    planned = await world.deploy(v2, dry_run=True)
    assert planned["status"] == "planned" and planned["operations"]
    assert await world.column_type("work_request", "remark") is None
    assert len(await world.meta_rows()) == 1


async def test_destructive_version_applies_after_reset(world: World) -> None:
    await world.deploy(await world.version(world.dsl))
    await world.insert_requests(1)
    changed = world.dsl
    description = field_of(changed, "work_request", "description")
    description["type"] = "string"
    description["max_length"] = 500
    version_id = await world.version(changed)
    assert (await world.deploy(version_id))["status"] == "rejected"

    reset = await world.client.post(
        f"/runtime/internal/apps/{world.app.code}/test-data/reset", headers=internal_headers()
    )
    assert reset.status_code == 200, reset.text
    assert reset.json()["data"]["rows_deleted_total"] == 1

    result = await world.deploy(version_id)
    assert result["status"] == "applied"
    assert [op["kind"] for op in result["operations"]] == ["recreate_column"]
    assert await world.column_type("work_request", "description") == "character varying(500)"


async def test_rollback_to_v1_keeps_v2_columns(world: World) -> None:
    v1 = await world.version(world.dsl)
    await world.deploy(v1)
    v2 = await world.version(dsl_v2(world.dsl))
    await world.deploy(v2)
    await world.insert_requests(2)

    result = await world.deploy(v1)

    assert result["status"] == "applied" and result["is_rollback"] is True
    assert result["from_app_version_id"] == str(v2)
    assert result["destructive"] == []
    retained = {(item["entity"], item["field"]) for item in result["retained"]}
    assert ("work_request", "remark") in retained and ("attachment_note", None) in retained
    # v2 的欄位與資料表都還在，資料不動
    assert await world.column_type("work_request", "remark") is not None
    assert "attachment_note" in await world.tables()
    assert await world.count("work_request") == 2
    assert [row["version"] for row in await world.meta_rows()] == [1, 2, 1]
