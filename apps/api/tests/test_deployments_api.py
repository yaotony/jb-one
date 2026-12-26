"""部署 API（#82）：`POST /applications/{id}/deployments`、`GET /deployments/{id}`。

worker 交付用 `app.state.enqueue_deployment` 換成只記錄的函式（實際執行見 test_deploy_worker.py）。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import pytest
from fastapi import FastAPI

from app.core.permissions import AUDITOR, GENERAL_USER, IT_ADMIN
from tests.application_helpers import application_of, dsl_for, make_version
from tests.conftest import ClientFactory, create_user
from tests.project_helpers import Actor, add_member, make_project, sign_in
from tests.runtime_helpers import execute

pytestmark = pytest.mark.integration

API = "/api/v1"


@dataclass
class World:
    database_url: str
    app: FastAPI
    owner: Actor
    member: Actor
    it_admin: Actor
    outsider: Actor
    auditor: Actor
    nobody: Actor
    project: dict[str, Any]
    application: dict[str, Any]
    queued: list[uuid.UUID] = field(default_factory=list)

    @property
    def application_id(self) -> str:
        return str(self.application["id"])

    async def version(self, **kwargs: Any) -> uuid.UUID:
        return await make_version(self.database_url, self.application, **kwargs)

    async def deploy(self, actor: Actor, version_id: uuid.UUID) -> Any:
        return await actor.post(
            f"{API}/applications/{self.application_id}/deployments",
            {"app_version_id": str(version_id)},
        )

    async def finish_all_deployments(self) -> None:
        await execute(
            self.database_url,
            "UPDATE deployments SET status = 'succeeded' WHERE application_id = $1",
            uuid.UUID(self.application_id),
        )


@pytest.fixture
async def world(migrated_database: str, make_auth_client: ClientFactory) -> AsyncIterator[World]:
    queued: list[uuid.UUID] = []
    holder: list[FastAPI] = []

    def configure(app: FastAPI) -> None:
        app.state.enqueue_deployment = queued.append
        holder.append(app)

    db = migrated_database
    async with make_auth_client(configure=configure) as client:
        owner = await sign_in(client, await create_user(db, roles=(GENERAL_USER,)))
        member = await sign_in(client, await create_user(db, roles=(GENERAL_USER,)))
        it_admin = await sign_in(client, await create_user(db, roles=(IT_ADMIN,)))
        outsider = await sign_in(client, await create_user(db, roles=(GENERAL_USER,)))
        auditor = await sign_in(client, await create_user(db, roles=(AUDITOR,)))
        nobody = await sign_in(client, await create_user(db))
        project = await make_project(owner, "部署測試")
        assert (await add_member(owner, project["id"], member.account)).status_code == 201
        application = await application_of(owner, project)
        yield World(
            db,
            holder[-1],
            owner,
            member,
            it_admin,
            outsider,
            auditor,
            nobody,
            project,
            application,
            queued,
        )


async def test_permission_matrix(world: World) -> None:
    v1 = await world.version()

    created = await world.deploy(world.owner, v1)
    assert created.status_code == 202, created.text
    data = created.json()["data"]
    assert data["status"] == "queued" and data["version"] == 1 and data["environment"] == "test"
    assert data["app_version_id"] == str(v1) and data["rollback_from"] is None
    assert data["deployed_by"]["id"] == str(world.owner.id)
    assert world.queued == [uuid.UUID(data["id"])]

    await world.finish_all_deployments()
    assert (await world.deploy(world.member, v1)).status_code == 403  # 一般成員看得到但不能部署
    assert (await world.deploy(world.auditor, v1)).status_code == 403  # 只有 read
    await world.finish_all_deployments()
    assert (await world.deploy(world.it_admin, v1)).status_code == 202  # applications.manage
    await world.finish_all_deployments()
    assert (await world.deploy(world.outsider, v1)).status_code == 404  # 看不到
    assert (await world.deploy(world.nobody, v1)).status_code == 403  # 沒有任何讀取權限碼
    assert len(world.queued) == 2


async def test_rejected_version_cannot_be_deployed(world: World) -> None:
    rejected = await world.version(status="rejected")

    response = await world.deploy(world.owner, rejected)

    assert response.status_code == 409
    assert response.json()["error"]["message"] == "已退回的版本不能部署"
    assert world.queued == []


async def test_deployment_in_progress_blocks_a_second_one(world: World) -> None:
    v1 = await world.version()
    assert (await world.deploy(world.owner, v1)).status_code == 202

    for status in ("queued", "running"):
        await execute(
            world.database_url,
            "UPDATE deployments SET status = $2 WHERE application_id = $1",
            uuid.UUID(world.application_id),
            status,
        )
        response = await world.deploy(world.owner, v1)
        assert response.status_code == 409, response.text
        assert response.json()["error"]["code"] == "DEPLOYMENT_IN_PROGRESS"

    await world.finish_all_deployments()
    assert (await world.deploy(world.owner, v1)).status_code == 202
    assert len(world.queued) == 2


async def test_version_of_another_application_is_rejected(world: World) -> None:
    other_project = await make_project(world.owner, "另一個應用")
    other = await application_of(world.owner, other_project)
    foreign = await make_version(world.database_url, other)

    for version_id in (foreign, uuid.uuid4()):
        response = await world.deploy(world.owner, version_id)
        assert response.status_code == 422, response.text
        body = response.json()["error"]
        assert body["code"] == "VALIDATION_ERROR"
        assert body["details"] == [
            {"field": "app_version_id", "message": "找不到這個版本，或它不屬於這個應用"}
        ]
    assert world.queued == []


async def test_rollback_from_is_the_current_test_version(world: World) -> None:
    v1 = await world.version()
    v2 = await world.version(as_test_version=True)  # v2 是目前測試版本
    v3 = await world.version()

    back = await world.deploy(world.owner, v1)
    assert back.status_code == 202, back.text
    assert back.json()["data"]["rollback_from"] == str(v2)
    await world.finish_all_deployments()

    same = await world.deploy(world.owner, v2)
    assert same.json()["data"]["rollback_from"] is None  # 同版本不算切回
    await world.finish_all_deployments()

    forward = await world.deploy(world.owner, v3)
    assert forward.json()["data"]["rollback_from"] is None
    listing = await world.owner.get(f"{API}/applications/{world.application_id}/deployments")
    assert [item["rollback_from"] for item in listing.json()["data"]].count(str(v2)) == 1


async def test_archived_project_cannot_deploy(world: World) -> None:
    v1 = await world.version()
    await execute(
        world.database_url,
        "UPDATE projects SET status = 'archived' WHERE id = $1",
        uuid.UUID(world.project["id"]),
    )

    response = await world.deploy(world.owner, v1)

    assert response.status_code == 409
    assert world.queued == []


async def test_get_deployment_visibility_and_detail(world: World) -> None:
    v1 = await world.version(dsl=dsl_for(world.application["code"]))
    created = (await world.deploy(world.owner, v1)).json()["data"]
    path = f"{API}/deployments/{created['id']}"

    owner_view = await world.owner.get(path)
    assert owner_view.status_code == 200, owner_view.text
    detail = owner_view.json()["data"]
    assert detail["id"] == created["id"] and detail["application_id"] == world.application_id
    assert detail["status"] == "queued" and detail["plan"] == {}
    assert detail["log"][0]["event"] == "queued"
    assert (await world.member.get(path)).status_code == 200
    assert (await world.it_admin.get(path)).status_code == 200
    assert (await world.auditor.get(path)).status_code == 200

    hidden = await world.outsider.get(path)
    assert hidden.status_code == 404 and hidden.json()["error"]["message"] == "找不到這筆部署"
    assert (await world.owner.get(f"{API}/deployments/{uuid.uuid4()}")).status_code == 404
    assert (await world.nobody.get(path)).status_code == 403
    assert (await world.nobody.get(f"{API}/deployments/{uuid.uuid4()}")).status_code == 403


async def test_enqueue_failure_marks_deployment_failed_and_returns_503(world: World) -> None:
    def broken(_: uuid.UUID) -> None:
        raise ConnectionError("broker down")

    world.app.state.enqueue_deployment = broken
    v1 = await world.version()

    response = await world.deploy(world.owner, v1)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SERVICE_UNAVAILABLE"
    [item] = (
        await world.owner.get(f"{API}/applications/{world.application_id}/deployments")
    ).json()["data"]
    assert item["status"] == "failed"
    detail = (await world.owner.get(f"{API}/deployments/{item['id']}")).json()["data"]
    assert detail["log"][-1]["error_code"] == "QUEUE_UNAVAILABLE"
    # 失敗的部署不擋下一次
    world.app.state.enqueue_deployment = world.queued.append
    assert (await world.deploy(world.owner, v1)).status_code == 202
