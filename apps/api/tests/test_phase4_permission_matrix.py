"""Phase 4 權限碼矩陣（P4-h #58）：七個內建角色 × 五個權限碼，以及 Phase 4 端點的允許／拒絕。

- 權限碼對應（不需要服務）：`applications.read`、`applications.manage`、`contracts.confirm`、
  `gitea.admin`、`app_secrets.manage` 對七個內建角色的有／沒有，期望值直接寫在這裡（不從被測程式
  推導），改權限對應時兩邊要一起改。
- 端點矩陣（需要 PostgreSQL）：Phase 4 的端點看不到應用時回 404、看得到但不能做回 403，所以和
  `test_admin_permission_matrix.py`（拒絕一律 403）分開，做法同 `test_applications.py` 的
  `test_builtin_role_matrix_for_other_peoples_application`。同一組端點在三種關係下各跑七個角色：
  不是專案成員（`outsider`）、專案成員但不是 owner（`member`）、專案 owner 成員（`owner`）。
- `gitea.admin` 目前沒有任何端點使用它（#47 只定義權限碼，Gitea 設定與備份狀態頁沒有做），所以只
  驗證角色對應；有端點時要在這裡補端點矩陣。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import insert, update
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.build_settings import BuildLogSettings
from app.core.permissions import (
    AUDITOR,
    DEPARTMENT_ADMIN,
    DEVELOPER,
    GENERAL_USER,
    IT_ADMIN,
    PROJECT_OWNER,
    ROLES,
    ROLES_BY_CODE,
    SYSTEM_ADMIN,
)
from app.models import CodeServiceBuild, Specification
from jb_one_codegen import render_repo
from jb_one_git.testing import FakeGitClient
from tests.application_helpers import make_version
from tests.conftest import ClientFactory
from tests.project_helpers import (
    PROJECTS,
    Actor,
    add_member,
    create_department,
    create_user_in,
    make_project,
    sign_in,
)

API = "/api/v1"
ALL_ROLES = tuple(role.code for role in ROLES)

# ---- 權限碼 × 內建角色（期望值寫死） ----

# 權限碼 → 擁有它的內建角色。其餘角色一律沒有。
EXPECTED_HOLDERS: dict[str, frozenset[str]] = {
    "applications.read": frozenset({SYSTEM_ADMIN, IT_ADMIN, AUDITOR}),
    "applications.manage": frozenset({SYSTEM_ADMIN, IT_ADMIN}),
    # Project Owner 角色有；System Admin、IT Admin 依「全部（扣掉 users.manage／roles.manage）」有
    "contracts.confirm": frozenset({SYSTEM_ADMIN, IT_ADMIN, PROJECT_OWNER}),
    "gitea.admin": frozenset({SYSTEM_ADMIN, IT_ADMIN}),
    "app_secrets.manage": frozenset({SYSTEM_ADMIN, IT_ADMIN}),
    # P5-c #74：資安掃描門檻與例外（IT Admin 依「全部扣掉」規則自動擁有）
    "security.manage": frozenset({SYSTEM_ADMIN, IT_ADMIN}),
}


@pytest.mark.parametrize("role", ALL_ROLES)
@pytest.mark.parametrize("code", sorted(EXPECTED_HOLDERS))
def test_phase4_permission_code_by_builtin_role(role: str, code: str) -> None:
    assert (code in ROLES_BY_CODE[role].permissions) is (role in EXPECTED_HOLDERS[code]), (
        f"{role} 對 {code} 的有／沒有和決定不符"
    )


def test_phase4_codes_are_all_covered_and_no_stale_code_services_codes() -> None:
    from app.core.permissions import PERMISSIONS

    # #40 的 code_services.read／manage 已併入 applications.read／manage（#44），不應該再出現
    assert not {code for code in PERMISSIONS if code.startswith("code_services.")}
    # Phase 4 新增的權限碼都在矩陣裡（新增 Phase 4 權限碼時要補矩陣）
    phase4 = {
        "applications.read",
        "applications.manage",
        "contracts.confirm",
        "gitea.admin",
        "app_secrets.manage",
        "security.manage",  # P5-c #74（程式碼服務的資安掃描閘門）
    }
    assert phase4 == set(EXPECTED_HOLDERS) <= PERMISSIONS.keys()


# ---- 端點矩陣 ----

BRANCH = "feature/report"
SERVICE = "report_api"
CONTRACT = {"endpoints": [{"method": "GET", "path": "/items", "summary": "列出項目"}]}
NO_PR_MESSAGE = "找不到 AI 任務開的這個 PR"

# 存取等級（角色與專案的關係決定）
NONE = "none"  # 看不到：一律 404
READ = "read"  # 看得到、不能管理：讀 200、管理 403
OWNER = "owner"  # 專案 owner 成員：能管理、能確認合約，但不能改憑證
FULL = "full"  # 具 applications.manage、contracts.confirm、app_secrets.manage（System／IT Admin）


@dataclass
class World:
    owner: Actor
    project: dict[str, Any]
    application_id: str
    service_id: str
    build_id: str
    old_version_id: uuid.UUID
    contract_id: uuid.UUID
    database_url: str
    department_id: uuid.UUID
    other_department_id: uuid.UUID
    client: httpx.AsyncClient


@pytest.fixture
async def world(
    migrated_database: str, make_auth_client: ClientFactory, tmp_path: Path
) -> AsyncIterator[World]:
    db = migrated_database
    fake = FakeGitClient()
    enqueued: list[Any] = []

    def configure(app: FastAPI) -> None:
        app.state.git_client = fake
        app.state.build_settings = BuildLogSettings(build_log_root=str(tmp_path / "build-logs"))
        # 建置與部署只建紀錄，不交給 worker（權限矩陣只看請求有沒有被放行）
        app.state.enqueue_build = enqueued.append
        app.state.enqueue_deployment = enqueued.append

    department_id = await create_department(db)
    other_department_id = await create_department(db)
    async with make_auth_client(configure=configure) as client:
        owner = await sign_in(client, await create_user_in(db, department_id, GENERAL_USER))
        project = await make_project(owner, "Phase 4 矩陣")
        response = await owner.get(f"{PROJECTS}/{project['id']}/application")
        assert response.status_code == 200, response.text
        application = response.json()["data"]
        repo = application["gitea_repo"]
        assert repo and application["repo"]["status"] == "ready"
        files: dict[str, str | None] = dict(render_repo([("api", SERVICE, CONTRACT)]))
        await fake.commit_files(repo, BRANCH, files, "add report_api")
        synced = await owner.post(
            f"{API}/applications/{application['id']}/services/sync", {"branch": BRANCH}
        )
        assert synced.status_code == 200, synced.text
        service_id = synced.json()["data"][0]["id"]
        triggered = await owner.post(f"{API}/services/{service_id}/builds", {"branch": BRANCH})
        assert triggered.status_code == 202, triggered.text
        build_id = triggered.json()["data"]["id"]
        engine = create_async_engine(db)
        try:
            async with engine.begin() as conn:
                # retry 只接受 failed 的建置
                await conn.execute(
                    update(CodeServiceBuild)
                    .where(CodeServiceBuild.id == uuid.UUID(build_id))
                    .values(status="failed", error_code="CHECKS_FAILED", error_message="測試用")
                )
                contract_id = await conn.scalar(
                    insert(Specification)
                    .values(
                        project_id=uuid.UUID(project["id"]),
                        document_type="service_contract",
                        content="# 服務合約",
                        version=1,
                        status="draft",
                    )
                    .returning(Specification.id)
                )
        finally:
            await engine.dispose()
        assert isinstance(contract_id, uuid.UUID)
        old_version = await make_version(db, application)
        await make_version(db, application, as_test_version=True)
        yield World(
            owner=owner,
            project=project,
            application_id=application["id"],
            service_id=service_id,
            build_id=build_id,
            old_version_id=old_version,
            contract_id=contract_id,
            database_url=db,
            department_id=department_id,
            other_department_id=other_department_id,
            client=client,
        )


Call = Callable[[World, Actor], Awaitable[httpx.Response]]


def _get(path: Callable[[World], str]) -> Call:
    async def call(w: World, actor: Actor) -> httpx.Response:
        return await actor.get(path(w))

    return call


def _post(path: Callable[[World], str], body: Callable[[World], dict[str, Any]]) -> Call:
    async def call(w: World, actor: Actor) -> httpx.Response:
        return await actor.post(path(w), body(w))

    return call


async def _put_secret(w: World, actor: Actor) -> httpx.Response:
    return await actor.put(
        f"{API}/applications/{w.application_id}/secrets", {"secrets": {"HR_API_KEY": "secret-1"}}
    )


async def _compare(w: World, actor: Actor) -> httpx.Response:
    versions = (await w.owner.get(f"{API}/applications/{w.application_id}/versions")).json()["data"]
    ids = {item["version"]: item["id"] for item in versions}
    return await actor.get(
        f"{API}/applications/{w.application_id}/versions/compare",
        **{"from": ids[1], "to": ids[2]},
    )


# 端點 → 各存取等級的預期狀態碼（NONE、READ、OWNER、FULL）
Expect = dict[str, int]
ENDPOINTS: list[tuple[str, Call, Expect]] = [
    (
        "GET /applications/{id}/services",
        _get(lambda w: f"{API}/applications/{w.application_id}/services"),
        {NONE: 404, READ: 200, OWNER: 200, FULL: 200},
    ),
    (
        "GET /services/{id}",
        _get(lambda w: f"{API}/services/{w.service_id}"),
        {NONE: 404, READ: 200, OWNER: 200, FULL: 200},
    ),
    (
        "GET /services/{id}/builds",
        _get(lambda w: f"{API}/services/{w.service_id}/builds"),
        {NONE: 404, READ: 200, OWNER: 200, FULL: 200},
    ),
    (
        "GET /builds/{id}",
        _get(lambda w: f"{API}/builds/{w.build_id}"),
        {NONE: 404, READ: 200, OWNER: 200, FULL: 200},
    ),
    (
        "GET /builds/{id}/log",
        _get(lambda w: f"{API}/builds/{w.build_id}/log"),
        {NONE: 404, READ: 200, OWNER: 200, FULL: 200},
    ),
    (
        "GET /builds/{id}/diff",
        _get(lambda w: f"{API}/builds/{w.build_id}/diff"),
        {NONE: 404, READ: 200, OWNER: 200, FULL: 200},
    ),
    (
        "POST /applications/{id}/services/sync",
        _post(
            lambda w: f"{API}/applications/{w.application_id}/services/sync",
            lambda _: {"branch": BRANCH},
        ),
        {NONE: 404, READ: 403, OWNER: 200, FULL: 200},
    ),
    (
        "POST /services/{id}/builds",
        _post(lambda w: f"{API}/services/{w.service_id}/builds", lambda _: {"branch": BRANCH}),
        {NONE: 404, READ: 403, OWNER: 202, FULL: 202},
    ),
    (
        "POST /builds/{id}/retry",
        _post(lambda w: f"{API}/builds/{w.build_id}/retry", lambda _: {}),
        {NONE: 404, READ: 403, OWNER: 202, FULL: 202},
    ),
    (
        # 沒有 AI 任務開的 PR：通過權限檢查的人拿到的是另一種 404（訊息不同，見測試內容）
        "POST /services/{id}/pull-requests/{n}/comments",
        _post(
            lambda w: f"{API}/services/{w.service_id}/pull-requests/1/comments",
            lambda _: {"body": "請修改"},
        ),
        {NONE: 404, READ: 403, OWNER: 404, FULL: 404},
    ),
    (
        "GET /applications/{id}/versions/compare",
        _compare,
        {NONE: 404, READ: 200, OWNER: 200, FULL: 200},
    ),
    (
        "POST /applications/{id}/environments/test/rollback",
        lambda w, actor: actor.post(
            f"{API}/applications/{w.application_id}/environments/test/rollback",
            {"app_version_id": str(w.old_version_id)},
        ),
        {NONE: 404, READ: 403, OWNER: 202, FULL: 202},
    ),
    (
        "POST /applications/{id}/publish",
        _post(lambda w: f"{API}/applications/{w.application_id}/publish", lambda _: {}),
        {NONE: 404, READ: 410, OWNER: 410, FULL: 410},
    ),
    (
        "GET /applications/{id}/secrets",
        _get(lambda w: f"{API}/applications/{w.application_id}/secrets"),
        {NONE: 404, READ: 403, OWNER: 200, FULL: 200},
    ),
    (
        "PUT /applications/{id}/secrets",
        _put_secret,
        {NONE: 404, READ: 403, OWNER: 403, FULL: 200},
    ),
    (
        "POST /specifications/{id}/confirm（service_contract）",
        lambda w, actor: actor.post(f"{API}/specifications/{w.contract_id}/confirm", {}),
        {NONE: 404, READ: 403, OWNER: 200, FULL: 200},
    ),
    (
        "POST /applications/{id}/repo/provision",
        _post(lambda w: f"{API}/applications/{w.application_id}/repo/provision", lambda _: {}),
        {NONE: 404, READ: 403, OWNER: 200, FULL: 200},
    ),
]

# 關係 → 各角色的存取等級。outsider：不是成員、也不在專案部門；member：專案成員（role=member）；
# owner：專案 owner 成員（Auditor 沒有 projects.create，但被指定為 owner 成員時一樣照 owner 算）。
LEVELS: dict[str, dict[str, str]] = {
    "outsider": {
        SYSTEM_ADMIN: FULL,
        IT_ADMIN: FULL,
        AUDITOR: READ,
        DEPARTMENT_ADMIN: NONE,
        PROJECT_OWNER: NONE,
        DEVELOPER: NONE,
        GENERAL_USER: NONE,
    },
    "member": {
        SYSTEM_ADMIN: FULL,
        IT_ADMIN: FULL,
        AUDITOR: READ,
        DEPARTMENT_ADMIN: READ,
        PROJECT_OWNER: READ,  # 平台角色是 Project Owner、但不是這個專案的 owner：不能確認合約
        DEVELOPER: READ,
        GENERAL_USER: READ,
    },
    "owner": {
        SYSTEM_ADMIN: FULL,
        IT_ADMIN: FULL,
        AUDITOR: OWNER,
        DEPARTMENT_ADMIN: OWNER,
        PROJECT_OWNER: OWNER,
        DEVELOPER: OWNER,
        GENERAL_USER: OWNER,
    },
}


async def _actor_for(world: World, relation: str, role: str) -> Actor:
    if relation == "outsider":
        account = await create_user_in(world.database_url, world.other_department_id, role)
    else:
        account = await create_user_in(world.database_url, world.department_id, role)
    actor = await sign_in(world.client, account)
    if relation != "outsider":
        added = await add_member(
            world.owner,
            world.project["id"],
            account,
            "owner" if relation == "owner" else "member",
        )
        assert added.status_code == 201, added.text
    return actor


@pytest.mark.integration
@pytest.mark.parametrize("role", ALL_ROLES)
@pytest.mark.parametrize("relation", ["outsider", "member", "owner"])
async def test_phase4_endpoint_matrix(world: World, relation: str, role: str) -> None:
    actor = await _actor_for(world, relation, role)
    level = LEVELS[relation][role]
    failures: list[str] = []
    for name, call, expected in ENDPOINTS:
        response = await call(world, actor)
        want = expected[level]
        if response.status_code != want:
            failures.append(
                f"{relation}/{role}（{level}）{name}：預期 {want}，實際 "
                f"{response.status_code} {response.text[:200]}"
            )
            continue
        body = response.json()
        if want == 403:
            assert body["error"]["code"] == "FORBIDDEN", (name, body)
        elif want == 404 and "pull-requests" in name:
            # 通過權限檢查後才會有的 404：訊息是「找不到 AI 任務開的這個 PR」，不是看不到服務
            if level == NONE:
                assert body["error"]["message"] != NO_PR_MESSAGE, (relation, role, name)
            else:
                assert body["error"]["message"] == NO_PR_MESSAGE, (relation, role, name)
        elif want == 410:
            assert body["error"]["code"] == "PUBLISH_ENDPOINT_REMOVED"
    assert not failures, "\n".join(failures)


def test_matrix_covers_every_role_and_every_endpoint_level() -> None:
    for relation, levels in LEVELS.items():
        assert set(levels) == set(ALL_ROLES), relation
    for name, _, expected in ENDPOINTS:
        assert set(expected) == {NONE, READ, OWNER, FULL}, name
    # 每個存取等級至少被一個角色在某個關係下用到
    used = {level for levels in LEVELS.values() for level in levels.values()}
    assert used == {NONE, READ, OWNER, FULL}


@pytest.mark.integration
async def test_unauthenticated_phase4_requests_get_401(world: World) -> None:
    for name, call, _ in ENDPOINTS:
        anonymous = Actor(world.owner.account, world.client, {})
        response = await call(world, anonymous)
        assert response.status_code == 401, (name, response.status_code)
        assert response.json()["error"]["code"] == "UNAUTHORIZED"
