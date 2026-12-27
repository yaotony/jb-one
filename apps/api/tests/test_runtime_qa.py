"""runtime 的 QA 執行環境（P5-b1 #75）：內部介面、合成身分、QA schema 的角色模型與隔離。"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from jb_one_agents.agents.qa import generate_fixtures
from jb_one_dsl import load_dsl
from jb_one_runtime.contracts import synthetic_department_id, synthetic_user_id
from tests.conftest import ClientFactory
from tests.runtime_crud_helpers import CrudWorld, crud_dsl, crud_world, valid_work_request
from tests.runtime_helpers import (
    RuntimeDb,
    fetch_all,
    internal_headers,
    runtime_client,
    runtime_db,
    user_token,
)

pytestmark = pytest.mark.integration

__all__ = ["runtime_db"]

# 平台身分資料的查詢：QA 模式一個都不能用到
_PLATFORM_QUERIES = (
    "user_profile",
    "user_names",
    "user_briefs",
    "department_names",
    "active_user_ids",
    "existing_department_ids",
    "department_tree_ids",
    "search_users",
    "list_departments",
    "role_member_ids",
    "all_active_user_ids",
    "department_node",
    "is_active_user",
    "active_user_by_employee_no",
)


@pytest.fixture
async def world(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory
) -> AsyncIterator[CrudWorld]:
    async with crud_world(runtime_db, redis_url, make_auth_client) as w:
        yield w


def _qa(world: CrudWorld, action: str) -> str:
    return f"/runtime/internal/qa/{world.app.code}/{action}"


async def _version_id(world: CrudWorld) -> uuid.UUID:
    [row] = await fetch_all(
        world.db.database_url,
        "SELECT test_version_id FROM applications WHERE id = $1",
        world.app.application_id,
    )
    return uuid.UUID(str(row["test_version_id"]))


async def _prepare(world: CrudWorld, run_id: uuid.UUID) -> httpx.Response:
    fixtures = generate_fixtures(load_dsl(crud_dsl(world.app.code)))
    return await world.client.post(
        _qa(world, "prepare"),
        headers=internal_headers(),
        json={
            "run_id": str(run_id),
            "version_id": str(await _version_id(world)),
            "fixtures": fixtures,
        },
    )


async def _execute(
    world: CrudWorld, user_key: str, method: str, path: str, body: Any = None
) -> tuple[int, Any]:
    response = await world.client.post(
        _qa(world, "execute"),
        headers=internal_headers(),
        json={"user_key": user_key, "method": method, "path": path, "body": body},
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    return int(data["status_code"]), data["body"]


async def _counts(world: CrudWorld, schema: str) -> dict[str, int]:
    tables = await fetch_all(
        world.db.database_url,
        "SELECT tablename FROM pg_tables WHERE schemaname = $1 ORDER BY tablename",
        schema,
    )
    result: dict[str, int] = {}
    for table in tables:
        name = table["tablename"]
        [row] = await fetch_all(
            world.db.database_url,
            f'SELECT count(*) AS n FROM "{schema}"."{name}"',  # noqa: S608 - 名稱來自 pg_tables
        )
        result[name] = int(row["n"])
    return result


async def _members(world: CrudWorld, role: str) -> set[str]:
    rows = await fetch_all(
        world.db.database_url,
        "SELECT m.rolname FROM pg_auth_members a JOIN pg_roles r ON r.oid = a.roleid "
        "JOIN pg_roles m ON m.oid = a.member WHERE r.rolname = $1",
        role,
    )
    return {row["rolname"] for row in rows}


async def test_internal_qa_endpoints_reject_user_tokens_and_wrong_secret(world: CrudWorld) -> None:
    token = user_token(world.users["a1"].id)
    for action in ("prepare", "execute", "teardown"):
        for headers in ({}, token, internal_headers("x" * 40)):
            response = await world.client.post(_qa(world, action), headers=headers, json={})
            assert response.status_code == 401, (action, response.text)
            assert response.json()["error"]["code"] == "UNAUTHORIZED"
    # QA 子應用沒有掛在任何 HTTP 路徑上：外部請求帶使用者 token 也碰不到
    for path in (
        f"/runtime/qa/apps/{world.app.code}/manifest",
        f"/runtime/qa/apps/{world.app.code}/entities/work_request/records",
    ):
        assert (await world.client.get(path, headers=token)).status_code == 404


async def test_prepare_execute_teardown_with_synthetic_identities_only(
    world: CrudWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    from jb_one_runtime import identity
    from jb_one_runtime.records import directory

    # 試用資料：測試環境裡有一筆申請人的需求單
    await world.create("a1")
    test_before = await _counts(world, world.app.schema)
    run_id = uuid.uuid4()
    prepared = await _prepare(world, run_id)
    assert prepared.status_code == 200, prepared.text
    qa_schema = f"app_{world.app.code}_qa"
    assert prepared.json()["data"]["schema_name"] == qa_schema

    # 角色模型比照正式環境：請求角色（只有 DML）給 runtime，擁有者只給 runtime_admin
    assert "runtime" in await _members(world, qa_schema)
    assert "runtime" not in await _members(world, f"{qa_schema}_owner")
    assert "runtime_admin" in await _members(world, f"{qa_schema}_owner")
    [owner] = await fetch_all(
        world.db.database_url,
        "SELECT r.rolname FROM pg_namespace n JOIN pg_roles r ON r.oid = n.nspowner "
        "WHERE n.nspname = $1",
        qa_schema,
    )
    assert owner["rolname"] == f"{qa_schema}_owner"

    # QA 模式不讀平台的 users、departments、app_role_assignments：查詢一律換成會失敗的版本
    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("QA 模式讀了平台的身分資料")

    for name in _PLATFORM_QUERIES:
        monkeypatch.setattr(directory, name, forbidden)
    monkeypatch.setattr(identity, "resolve_app_roles", forbidden)

    applicant = "r0_sales"
    status, created = await _execute(
        world, applicant, "POST", "/entities/work_request/records", valid_work_request()
    )
    assert status == 201, created
    record = created["data"]
    assert record["values"]["created_by"] == str(synthetic_user_id(run_id, applicant))
    assert record["values"]["created_department_id"] == str(
        synthetic_department_id(run_id, "sales")
    )
    assert record["display"]["created_by"] == "申請人（業務部）"
    status, listed = await _execute(world, applicant, "GET", "/entities/work_request/records")
    assert status == 200 and [r["id"] for r in listed["data"]] == [record["id"]]
    # 送出 → 部門主管（夾具的 mgr_sales）核准；QA schema 的 outbox 的環境是 qa
    status, submitted = await _execute(
        world,
        applicant,
        "POST",
        f"/entities/work_request/records/{record['id']}/transitions/submit",
        {"comment": "QA"},
    )
    assert status == 200, submitted
    status, view = await _execute(
        world, "mgr_sales", "GET", f"/entities/work_request/records/{record['id']}/approvals"
    )
    assert status == 200 and view["data"]["approval_actions"] == ["approve", "reject"]
    status, users = await _execute(
        world, applicant, "GET", "/directory/users?q=%E7%B8%BD%E5%85%AC%E5%8F%B8%E4%B8%BB%E7%AE%A1"
    )
    assert status == 200 and [u["employee_no"] for u in users["data"]] == ["mgr_hq"]
    outbox = await fetch_all(
        world.db.database_url,
        f'SELECT payload FROM "{qa_schema}".outbox',  # noqa: S608 - 測試用
    )
    assert outbox and all('"environment": "qa"' in str(row["payload"]) for row in outbox)
    # QA 的事件只留在 QA schema，不寫平台 event_outbox、不會送到 n8n（#68，合成身分不能寄信）
    [leaked] = await fetch_all(
        world.db.database_url,
        "SELECT count(*) AS n FROM event_outbox WHERE payload->>'record_id' = $1 "
        "OR payload->>'environment' = 'qa'",
        record["id"],
    )
    assert leaked["n"] == 0
    monkeypatch.undo()

    # 測試環境的資料完全沒變（ADR-0004）
    assert await _counts(world, world.app.schema) == test_before

    torn = await world.client.post(_qa(world, "teardown"), headers=internal_headers())
    assert torn.status_code == 200 and torn.json()["data"] == {
        "code": world.app.code,
        "dropped": True,
        "kept": False,
    }
    assert not await fetch_all(
        world.db.database_url, "SELECT 1 FROM pg_namespace WHERE nspname = $1", qa_schema
    )
    assert not await fetch_all(
        world.db.database_url,
        "SELECT 1 FROM pg_roles WHERE rolname = ANY($1::text[])",
        [qa_schema, f"{qa_schema}_owner"],
    )
    after = await world.client.post(
        _qa(world, "execute"),
        headers=internal_headers(),
        json={"user_key": applicant, "method": "GET", "path": "/manifest"},
    )
    assert after.status_code == 409 and after.json()["error"]["code"] == "QA_NOT_PREPARED"


async def test_same_pipeline_for_platform_and_fixture_identities(world: CrudWorld) -> None:
    """同一份 DSL：平台使用者與合成使用者（同樣的應用角色）得到一樣的 manifest、錯誤與範圍。"""
    assert (await _prepare(world, uuid.uuid4())).status_code == 200
    test_prefix = f"/runtime/test/apps/{world.app.code}"
    pairs = {"m": "r3_sales", "s": "r1_sales", "a1": "r0_sales"}  # 主管、資訊部人員、申請人
    for platform_user, synthetic in pairs.items():
        token = user_token(world.users[platform_user].id)
        manifest = (await world.client.get(f"{test_prefix}/manifest", headers=token)).json()["data"]
        status, qa_manifest = await _execute(world, synthetic, "GET", "/manifest")
        assert status == 200
        qa_data = qa_manifest["data"]
        for key in ("menu", "pages", "entities", "dashboards"):
            assert qa_data.get(key) == manifest.get(key), (platform_user, key)
        assert [r["code"] for r in qa_data["user"]["roles"]] == [
            r["code"] for r in manifest["user"]["roles"]
        ]
        assert qa_data["environment"] == "qa" and manifest["environment"] == "test"

        empty = await world.client.post(
            f"{test_prefix}/entities/work_request/records", headers=token, json={}
        )
        status, qa_empty = await _execute(
            world, synthetic, "POST", "/entities/work_request/records", {}
        )
        assert status == empty.status_code
        assert qa_empty == empty.json()

        memo = await world.client.get(f"{test_prefix}/entities/memo/records", headers=token)
        status, _ = await _execute(world, synthetic, "GET", "/entities/memo/records")
        assert status == memo.status_code


async def test_prepare_rebuilds_schema_and_keep_schema_setting(
    world: CrudWorld, runtime_db: RuntimeDb, redis_url: str
) -> None:
    assert (await _prepare(world, uuid.uuid4())).status_code == 200
    status, _ = await _execute(
        world, "r0_sales", "POST", "/entities/work_request/records", valid_work_request()
    )
    assert status == 201
    # 再 prepare 一次：舊的 QA schema 連同資料重建
    assert (await _prepare(world, uuid.uuid4())).status_code == 200
    status, listed = await _execute(world, "r0_sales", "GET", "/entities/work_request/records")
    assert status == 200 and listed["data"] == []

    async with runtime_client(runtime_db, redis_url, qa_keep_schema=True) as keeping:
        torn = await keeping.post(_qa(world, "teardown"), headers=internal_headers())
        assert torn.json()["data"] == {"code": world.app.code, "dropped": False, "kept": True}
    qa_schema = f"app_{world.app.code}_qa"
    assert await fetch_all(
        world.db.database_url, "SELECT 1 FROM pg_namespace WHERE nspname = $1", qa_schema
    )
    # 保留時登記也還在（方便除錯）
    status, _ = await _execute(world, "r0_sales", "GET", "/entities/work_request/records")
    assert status == 200


async def test_validation_errors(world: CrudWorld) -> None:
    response = await world.client.post(
        _qa(world, "execute"),
        headers=internal_headers(),
        json={"user_key": "r0_sales", "method": "GET", "path": "/manifest"},
    )
    assert response.status_code == 409 and response.json()["error"]["code"] == "QA_NOT_PREPARED"

    fixtures = generate_fixtures(load_dsl(crud_dsl(world.app.code)))
    fixtures["users"][0]["app_roles"] = ["no_such_role"]
    bad_role = await world.client.post(
        _qa(world, "prepare"),
        headers=internal_headers(),
        json={
            "run_id": str(uuid.uuid4()),
            "version_id": str(await _version_id(world)),
            "fixtures": fixtures,
        },
    )
    assert bad_role.status_code == 422, bad_role.text
    cyclic = generate_fixtures(load_dsl(crud_dsl(world.app.code)))
    cyclic["departments"][0]["parent_key"] = cyclic["departments"][1]["key"]
    response = await world.client.post(
        _qa(world, "prepare"),
        headers=internal_headers(),
        json={
            "run_id": str(uuid.uuid4()),
            "version_id": str(await _version_id(world)),
            "fixtures": cyclic,
        },
    )
    assert response.status_code == 422
    other_version = await world.client.post(
        _qa(world, "prepare"),
        headers=internal_headers(),
        json={
            "run_id": str(uuid.uuid4()),
            "version_id": str(uuid.uuid4()),
            "fixtures": generate_fixtures(load_dsl(crud_dsl(world.app.code))),
        },
    )
    assert other_version.status_code == 404

    assert (await _prepare(world, uuid.uuid4())).status_code == 200
    for user_key, path, status in (
        ("nobody", "/manifest", 422),
        ("r0_sales", "/../internal/deployments", 422),
        ("r0_sales", "//manifest", 422),
    ):
        response = await world.client.post(
            _qa(world, "execute"),
            headers=internal_headers(),
            json={"user_key": user_key, "method": "GET", "path": path},
        )
        assert response.status_code == status, (user_key, path, response.text)
    # 路徑只能落在這個應用之下
    status, _ = await _execute(world, "r0_sales", "GET", "/entities/nope/records")
    assert status == 404
