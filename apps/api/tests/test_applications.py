"""Application 與應用 repo（P4-a #47）：建立 Project 自動建立 Application 與 Gitea repo、
Gitea 失敗時的重試、版本與部署列表、可見性與權限。

Gitea 一律用記憶體假實作（`jb_one_git.testing.FakeGitClient`），透過 `app.state.git_client` 注入。
"""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.crypto import SecretCipher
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
from app.models import AppRepository, AppVersion, Deployment
from app.services.applications import load_repo_token
from jb_one_git import GitPermissionError, RepoInfo
from jb_one_git.testing import FakeGitClient
from tests.auth_helpers import audit_rows
from tests.conftest import ClientFactory, create_user
from tests.project_helpers import (
    PROJECTS,
    Actor,
    add_member,
    create_department,
    create_user_in,
    make_project,
    sign_in,
)

pytestmark = pytest.mark.integration

APPLICATIONS = "/api/v1/applications"
CODE_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")


@dataclass
class Harness:
    fake: FakeGitClient | None
    apps: list[FastAPI] = field(default_factory=list)

    def configure(self, app: FastAPI) -> None:
        if self.fake is not None:
            app.state.git_client = self.fake
        self.apps.append(app)

    @property
    def cipher(self) -> SecretCipher:
        cipher: SecretCipher = self.apps[-1].state.secret_cipher
        return cipher


def application_path(project: dict[str, Any]) -> str:
    return f"{PROJECTS}/{project['id']}/application"


async def get_application(actor: Actor, project: dict[str, Any]) -> dict[str, Any]:
    response = await actor.get(application_path(project))
    assert response.status_code == 200, response.text
    data: dict[str, Any] = response.json()["data"]
    return data


async def provision(actor: Actor, application_id: str) -> httpx.Response:
    return await actor.post(f"{APPLICATIONS}/{application_id}/repo/provision", {})


async def repo_row(database_url: str, application_id: str) -> AppRepository:
    engine = create_async_engine(database_url)
    try:
        async with AsyncSession(engine) as session:
            row = await session.scalar(
                select(AppRepository).where(
                    AppRepository.application_id == uuid.UUID(application_id)
                )
            )
            assert row is not None
            return row
    finally:
        await engine.dispose()


async def decrypt_token(database_url: str, cipher: SecretCipher, application_id: str) -> str | None:
    engine = create_async_engine(database_url)
    try:
        async with AsyncSession(engine) as session:
            return await load_repo_token(session, cipher, uuid.UUID(application_id))
    finally:
        await engine.dispose()


async def run_sql(database_url: str, statement: Any) -> Any:
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            return await conn.execute(statement)
    finally:
        await engine.dispose()


# ---- 建立 Project → Application＋Gitea repo ----


async def test_creating_project_creates_application_repo_and_token(
    migrated_database: str, make_auth_client: ClientFactory, capfd: pytest.CaptureFixture[str]
) -> None:
    fake = FakeGitClient()
    harness = Harness(fake)
    owner_account = await create_user(migrated_database, roles=(GENERAL_USER,))
    async with make_auth_client(configure=harness.configure) as client:
        owner = await sign_in(client, owner_account)
        created = await owner.post(PROJECTS, {"name": "IT Request 管理"})
        assert created.status_code == 201, created.text
        project = created.json()["data"]
        application = await get_application(owner, project)
        by_id = await owner.get(f"{APPLICATIONS}/{application['id']}")
        versions = await owner.get(f"{APPLICATIONS}/{application['id']}/versions")
        deployments = await owner.get(f"{APPLICATIONS}/{application['id']}/deployments")
        again = await provision(owner, application["id"])

    assert application["project_id"] == project["id"]
    assert application["name"] == "IT Request 管理"
    assert application["status"] == "draft"
    assert application["owner"]["id"] == str(owner_account.id)
    assert application["can_manage"] is True
    code = application["code"]
    assert CODE_RE.match(code)
    assert code.startswith("it_request_")
    assert application["gitea_repo"] == f"jb-one-apps/{code}"
    assert application["repo"]["status"] == "ready"
    assert application["repo"]["attempts"] == 1
    assert application["repo"]["last_error"] is None

    repo = fake.repo(application["gitea_repo"])
    protection = repo.protections["main"]
    assert protection.push_enabled is False
    assert protection.required_status_contexts == ("jb-one/checks",)
    assert len(repo.tokens) == 1
    token = repo.tokens[0]
    assert repo.collaborators == {token.username: "write"}
    assert token.scopes == ("write:repository", "write:issue")

    # 已建立好時重試是 no-op
    assert again.status_code == 200
    assert fake.calls.count("create_repo") == 1

    # token 只以密文存放，worker 用 load_repo_token 解得回來
    row = await repo_row(migrated_database, application["id"])
    assert row.token_ciphertext and token.token not in row.token_ciphertext
    assert await decrypt_token(migrated_database, harness.cipher, application["id"]) == token.token

    # token 不出現在任何 API 回應、稽核或日誌
    for response in (created, by_id, versions, deployments, again):
        assert response.status_code == 200 or response.status_code == 201
        assert token.token not in response.text
        assert token.name not in response.text
    assert by_id.json()["data"] == application
    assert versions.json()["data"] == [] and deployments.json()["data"] == []
    actions = {
        row.action: row
        for row in await audit_rows(migrated_database, user_id=owner_account.id)
        if row.resource_id == application["id"]
    }
    assert {"application.create", "application.repo.create", "application.repo.token_create"} <= (
        actions.keys()
    )
    assert actions["application.repo.token_create"].details["repo"] == application["gitea_repo"]
    for audit in actions.values():
        assert token.token not in str(audit.details)
    logs = capfd.readouterr()
    assert token.token not in logs.out + logs.err


async def test_application_code_for_non_ascii_name_is_valid_and_unique(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    harness = Harness(FakeGitClient())
    async with make_auth_client(configure=harness.configure) as client:
        owner = await sign_in(client, await create_user(migrated_database, roles=(GENERAL_USER,)))
        first = await get_application(owner, await make_project(owner, "設備報修系統"))
        second = await get_application(owner, await make_project(owner, "設備報修系統"))

    for app_data in (first, second):
        assert CODE_RE.match(app_data["code"])
        assert app_data["code"].startswith("app_")
    assert first["code"] != second["code"]


async def test_gitea_failure_keeps_project_and_retry_fills_repo(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    fake = FakeGitClient()
    fake.fail("create_repo", times=None)
    harness = Harness(fake)
    owner_account = await create_user(migrated_database, roles=(GENERAL_USER,))
    async with make_auth_client(configure=harness.configure) as client:
        owner = await sign_in(client, owner_account)
        created = await owner.post(PROJECTS, {"name": "Gitea down"})
        assert created.status_code == 201, created.text
        project = created.json()["data"]
        assert (await owner.get(f"{PROJECTS}/{project['id']}")).status_code == 200
        failed = await get_application(owner, project)

        still_down = await provision(owner, failed["id"])

        fake.recover()
        retried = await provision(owner, failed["id"])

    assert failed["gitea_repo"] is None
    assert failed["repo"]["status"] == "failed"
    assert failed["repo"]["last_error_code"] == "GIT_UNAVAILABLE"
    assert failed["repo"]["attempts"] == 1

    assert still_down.status_code == 503
    assert still_down.json()["error"]["code"] == "GIT_PROVISION_FAILED"

    assert retried.status_code == 200, retried.text
    data = retried.json()["data"]
    assert data["gitea_repo"] == f"jb-one-apps/{failed['code']}"
    assert data["repo"]["status"] == "ready"
    assert data["repo"]["attempts"] == 3
    assert data["repo"]["last_error"] is None
    assert fake.repo(data["gitea_repo"]).protections["main"].push_enabled is False
    assert len(fake.repo(data["gitea_repo"]).tokens) == 1

    failures = await audit_rows(
        migrated_database, user_id=owner_account.id, action="application.repo.provision_failed"
    )
    assert [row.details["error_code"] for row in failures] == ["GIT_UNAVAILABLE"] * 2
    assert failures[0].details["step"] == "create_repo"


async def test_partial_failure_after_repo_creation_is_retried_idempotently(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    fake = FakeGitClient()
    fake.fail("create_repo_token", GitPermissionError("Gitea 管理 token 權限不足"))
    harness = Harness(fake)
    async with make_auth_client(configure=harness.configure) as client:
        owner = await sign_in(client, await create_user(migrated_database, roles=(GENERAL_USER,)))
        failed = await get_application(owner, await make_project(owner, "half done"))
        retried = await provision(owner, failed["id"])

    assert failed["gitea_repo"] is None
    assert failed["repo"]["last_error_code"] == "GIT_PERMISSION_DENIED"
    assert "權限不足" in failed["repo"]["last_error"]
    assert retried.status_code == 200, retried.text
    full_name = retried.json()["data"]["gitea_repo"]
    assert list(fake.repos) == [full_name]
    assert len(fake.repo(full_name).tokens) == 1


class SlowFakeGitClient(FakeGitClient):
    """建 repo 時停一下，讓第二個重試在第一個持有鎖的期間進來。"""

    async def create_repo(self, name: str, *, description: str = "") -> RepoInfo:
        await asyncio.sleep(0.3)
        return await super().create_repo(name, description=description)


async def test_concurrent_retries_provision_only_once(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    fake = SlowFakeGitClient()
    fake.fail("create_repo")
    harness = Harness(fake)
    async with make_auth_client(configure=harness.configure) as client:
        owner = await sign_in(client, await create_user(migrated_database, roles=(GENERAL_USER,)))
        failed = await get_application(owner, await make_project(owner, "concurrent"))
        first, second = await asyncio.gather(
            provision(owner, failed["id"]), provision(owner, failed["id"])
        )

    assert (first.status_code, second.status_code) == (200, 200)
    assert first.json()["data"]["gitea_repo"] == second.json()["data"]["gitea_repo"]
    assert fake.calls.count("create_repo_token") == 1
    assert len(fake.all_tokens()) == 1


class BrokenGitClient(FakeGitClient):
    """丟出不是 GitError 的意外例外（例如 client 的 bug）。"""

    async def protect_branch(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("unexpected http://internal.example/secret-path")


async def test_unexpected_git_error_still_creates_project(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    harness = Harness(BrokenGitClient())
    async with make_auth_client(configure=harness.configure) as client:
        owner = await sign_in(client, await create_user(migrated_database, roles=(GENERAL_USER,)))
        created = await owner.post(PROJECTS, {"name": "unexpected"})
        assert created.status_code == 201, created.text
        application = await get_application(owner, created.json()["data"])
        retried = await provision(owner, application["id"])

    assert application["gitea_repo"] is None
    assert application["repo"]["status"] == "failed"
    assert application["repo"]["last_error_code"] == "GIT_UNAVAILABLE"
    assert "RuntimeError" in application["repo"]["last_error"]
    assert "internal.example" not in application["repo"]["last_error"]
    assert retried.status_code == 503


async def test_without_gitea_configured_application_is_pending_retry(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    harness = Harness(None)
    async with make_auth_client(configure=harness.configure) as client:
        owner = await sign_in(client, await create_user(migrated_database, roles=(GENERAL_USER,)))
        application = await get_application(owner, await make_project(owner, "no gitea"))
        response = await provision(owner, application["id"])

    assert application["gitea_repo"] is None
    assert application["repo"]["status"] == "failed"
    assert application["repo"]["last_error_code"] == "GIT_NOT_CONFIGURED"
    assert application["repo"]["attempts"] == 0
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "GIT_NOT_CONFIGURED"


async def test_archived_project_cannot_provision_repo(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    fake = FakeGitClient()
    fake.fail("create_repo")
    harness = Harness(fake)
    async with make_auth_client(configure=harness.configure) as client:
        owner = await sign_in(client, await create_user(migrated_database, roles=(GENERAL_USER,)))
        project = await make_project(owner, "to archive")
        application = await get_application(owner, project)
        assert (await owner.delete(f"{PROJECTS}/{project['id']}")).status_code == 200
        response = await provision(owner, application["id"])

    assert response.status_code == 409


# ---- 版本與部署列表 ----


async def test_versions_and_deployments_are_listed_newest_first(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    harness = Harness(FakeGitClient())
    owner_account = await create_user(migrated_database, roles=(GENERAL_USER,))
    async with make_auth_client(configure=harness.configure) as client:
        owner = await sign_in(client, owner_account)
        application = await get_application(owner, await make_project(owner, "versions"))
        app_id = uuid.UUID(application["id"])
        version_ids = []
        for number in (1, 2):
            version_ids.append(
                (
                    await run_sql(
                        migrated_database,
                        insert(AppVersion)
                        .values(
                            application_id=app_id,
                            version=number,
                            dsl={"dsl_version": "1.0"},
                            dsl_version="1.0",
                            status="superseded" if number == 1 else "deployed",
                            change_summary=f"第 {number} 版",
                            created_by=owner_account.id,
                            services={"api": "sha256:abc"} if number == 2 else {},
                            git_commit_hash="a" * 40 if number == 2 else None,
                        )
                        .returning(AppVersion.id),
                    )
                ).scalar_one()
            )
        await run_sql(
            migrated_database,
            insert(Deployment).values(
                application_id=app_id,
                app_version_id=version_ids[1],
                status="succeeded",
                triggered_by="user",
                deployed_by=owner_account.id,
                plan={"ddl": ["CREATE TABLE x ()"]},
            ),
        )
        versions = await owner.get(f"{APPLICATIONS}/{app_id}/versions", page_size=1)
        deployments = await owner.get(f"{APPLICATIONS}/{app_id}/deployments")

    assert versions.status_code == 200, versions.text
    body = versions.json()
    assert body["meta"]["total"] == 2
    [latest] = body["data"]
    assert latest["version"] == 2
    assert latest["status"] == "deployed"
    assert latest["services"] == {"api": "sha256:abc"}
    assert latest["git_commit_hash"] == "a" * 40
    assert latest["created_by"]["id"] == str(owner_account.id)
    assert "dsl" not in latest

    assert deployments.status_code == 200, deployments.text
    [deployment] = deployments.json()["data"]
    assert deployment["version"] == 2
    assert deployment["environment"] == "test"
    assert deployment["status"] == "succeeded"
    assert "plan" not in deployment


# ---- 可見性與權限 ----


@dataclass
class World:
    database_url: str
    project: dict[str, Any]
    application: dict[str, Any]
    owner: Actor
    member: Actor
    outsider: Actor
    it_admin: Actor
    auditor: Actor
    no_role: Actor


@pytest.fixture
async def world(migrated_database: str, make_auth_client: ClientFactory) -> AsyncIterator[World]:
    db = migrated_database
    department = await create_department(db)
    other_department = await create_department(db)
    harness = Harness(FakeGitClient())
    async with make_auth_client(configure=harness.configure) as client:
        owner = await sign_in(client, await create_user_in(db, department, GENERAL_USER))
        member = await sign_in(client, await create_user_in(db, department, GENERAL_USER))
        outsider = await sign_in(client, await create_user_in(db, department, GENERAL_USER))
        it_admin = await sign_in(client, await create_user_in(db, other_department, IT_ADMIN))
        auditor = await sign_in(client, await create_user_in(db, other_department, AUDITOR))
        no_role = await sign_in(client, await create_user_in(db, department))
        project = await make_project(owner, "權限測試")
        added = await add_member(owner, project["id"], no_role.account)
        assert added.status_code == 201, added.text
        added = await add_member(owner, project["id"], member.account)
        assert added.status_code == 201, added.text
        application = await get_application(owner, project)
        yield World(db, project, application, owner, member, outsider, it_admin, auditor, no_role)


def read_calls(world: World) -> list[tuple[str, str]]:
    app_id = world.application["id"]
    return [
        ("GET /projects/{id}/application", application_path(world.project)),
        ("GET /applications/{id}", f"{APPLICATIONS}/{app_id}"),
        ("GET /applications/{id}/versions", f"{APPLICATIONS}/{app_id}/versions"),
        ("GET /applications/{id}/deployments", f"{APPLICATIONS}/{app_id}/deployments"),
    ]


async def test_read_endpoints_follow_project_visibility(world: World) -> None:
    expected = {
        "member": (world.member, 200),
        "outsider": (world.outsider, 404),
        "it_admin": (world.it_admin, 200),
        "auditor": (world.auditor, 200),
        # 是成員但沒有任何平台角色（沒有 projects.read）
        "no_role": (world.no_role, 403),
    }
    failures: list[str] = []
    for label, (actor, status) in expected.items():
        for name, path in read_calls(world):
            response = await actor.get(path)
            if response.status_code != status:
                failures.append(f"{label} {name}：預期 {status}，實際 {response.status_code}")
    assert not failures, "\n".join(failures)

    member_view = await get_application(world.member, world.project)
    assert member_view["can_manage"] is False
    admin_view = await get_application(world.it_admin, world.project)
    assert admin_view["can_manage"] is True
    auditor_view = await get_application(world.auditor, world.project)
    assert auditor_view["can_manage"] is False


async def test_provision_requires_owner_or_applications_manage(world: World) -> None:
    app_id = world.application["id"]
    expected = {
        "owner": (world.owner, 200),
        "member": (world.member, 403),
        "outsider": (world.outsider, 404),
        "it_admin": (world.it_admin, 200),
        "auditor": (world.auditor, 403),
    }
    for label, (actor, status) in expected.items():
        response = await provision(actor, app_id)
        assert response.status_code == status, (label, response.text)
        if status == 403:
            assert response.json()["error"]["code"] == "FORBIDDEN"


async def test_unknown_application_and_unauthenticated(world: World) -> None:
    missing = uuid.uuid4()
    assert (await world.it_admin.get(f"{APPLICATIONS}/{missing}")).status_code == 404
    assert (await world.it_admin.get(f"{PROJECTS}/{missing}/application")).status_code == 404
    client = world.owner.client
    for method, path in (
        ("GET", f"{APPLICATIONS}/{world.application['id']}"),
        ("GET", application_path(world.project)),
        ("POST", f"{APPLICATIONS}/{world.application['id']}/repo/provision"),
    ):
        response = await client.request(method, path)
        assert response.status_code == 401, (method, path)


# 內建角色 × application 端點（使用者不是該專案成員、也不在該專案部門）
SEES_ALL = {SYSTEM_ADMIN, IT_ADMIN, AUDITOR}
MANAGES_ALL = {SYSTEM_ADMIN, IT_ADMIN}


@pytest.mark.parametrize("role", [role.code for role in ROLES])
async def test_builtin_role_matrix_for_other_peoples_application(
    role: str, migrated_database: str, make_auth_client: ClientFactory
) -> None:
    db = migrated_database
    project_department = await create_department(db)
    actor_department = await create_department(db)
    harness = Harness(FakeGitClient())
    async with make_auth_client(configure=harness.configure) as client:
        owner = await sign_in(client, await create_user_in(db, project_department, GENERAL_USER))
        actor = await sign_in(client, await create_user_in(db, actor_department, role))
        project = await make_project(owner, f"matrix {role}")
        application = await get_application(owner, project)
        read = await actor.get(f"{APPLICATIONS}/{application['id']}")
        manage = await provision(actor, application["id"])

    assert read.status_code == (200 if role in SEES_ALL else 404), read.text
    if role in MANAGES_ALL:
        assert manage.status_code == 200, manage.text
    elif role in SEES_ALL:
        assert manage.status_code == 403
    else:
        assert manage.status_code == 404


async def test_department_admin_sees_applications_in_own_department_tree(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    db = migrated_database
    department = await create_department(db)
    harness = Harness(FakeGitClient())
    async with make_auth_client(configure=harness.configure) as client:
        owner = await sign_in(client, await create_user_in(db, department, PROJECT_OWNER))
        dept_admin = await sign_in(client, await create_user_in(db, department, DEPARTMENT_ADMIN))
        developer = await sign_in(client, await create_user_in(db, department, DEVELOPER))
        application = await get_application(owner, await make_project(owner, "部門"))
        seen = await dept_admin.get(f"{APPLICATIONS}/{application['id']}")
        hidden = await developer.get(f"{APPLICATIONS}/{application['id']}")
        manage = await provision(dept_admin, application["id"])

    assert seen.status_code == 200
    assert seen.json()["data"]["can_manage"] is False
    assert hidden.status_code == 404
    assert manage.status_code == 403
