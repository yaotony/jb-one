"""P5-f（#78）：應用程式中心的顯示與彙總——`environments`、版本標記、部署管理中心、Dashboard 數字。

資料直接用 SQL 準備（不透過被測 API）；可見性沿用 `test_applications_center` 的矩陣。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import insert, update
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.permissions import AUDITOR, DEPARTMENT_ADMIN, GENERAL_USER, IT_ADMIN, PROJECT_OWNER
from app.models import Application, AppVersion, Deployment, QaRun, ReleaseRequest
from app.services.dashboard_apps import month_range
from tests.application_helpers import application_of, assign_role, make_version
from tests.conftest import ClientFactory
from tests.project_helpers import (
    SUMMARY,
    Actor,
    add_member,
    create_department,
    create_user_in,
    make_project,
    sign_in,
)

pytestmark = pytest.mark.integration

APPLICATIONS = "/api/v1/applications"
DEPLOYMENTS = "/api/v1/deployments"


@dataclass
class World:
    db: str
    tag: str
    application: dict[str, Any]
    app_id: uuid.UUID
    v1: uuid.UUID
    v2: uuid.UUID
    owner: Actor
    member: Actor
    outsider: Actor
    assigned: Actor
    dept_admin: Actor
    foreign_dept_admin: Actor
    it_admin: Actor
    auditor: Actor
    nobody: Actor

    async def execute(self, statement: Any) -> None:
        engine = create_async_engine(self.db)
        try:
            async with engine.begin() as conn:
                await conn.execute(statement)
        finally:
            await engine.dispose()

    async def deploy(
        self,
        version_id: uuid.UUID,
        *,
        environment: str = "test",
        status: str = "succeeded",
        triggered_by: str = "user",
        created_at: datetime | None = None,
        completed_at: datetime | None = None,
        **extra: Any,
    ) -> uuid.UUID:
        row_id = uuid.uuid4()
        values: dict[str, Any] = {
            "id": row_id,
            "application_id": self.app_id,
            "app_version_id": version_id,
            "environment": environment,
            "status": status,
            "triggered_by": triggered_by,
            "completed_at": completed_at,
            **extra,
        }
        if created_at is not None:
            values["created_at"] = created_at
        await self.execute(insert(Deployment).values(**values))
        return row_id

    async def publish(self, version_id: uuid.UUID) -> None:
        await self.execute(
            update(Application)
            .where(Application.id == self.app_id)
            .values(status="published", current_version_id=version_id, published_at=NOW)
        )

    async def release(self, version_id: uuid.UUID, status: str, **extra: Any) -> uuid.UUID:
        row_id = uuid.uuid4()
        values: dict[str, Any] = {
            "id": row_id,
            "application_id": self.app_id,
            "app_version_id": version_id,
            "change_class": "code",
            "status": status,
            "requested_by": self.owner.id,
            **extra,
        }
        await self.execute(insert(ReleaseRequest).values(**values))
        return row_id

    async def qa_run(self, status: str, completed_at: datetime | None) -> None:
        await self.execute(
            insert(QaRun).values(
                application_id=self.app_id,
                app_version_id=self.v1,
                status=status,
                triggered_by="user",
                completed_at=completed_at,
            )
        )


NOW = datetime.now(UTC)


@pytest.fixture
async def world(migrated_database: str, make_auth_client: ClientFactory) -> AsyncIterator[World]:
    db = migrated_database
    tag = uuid.uuid4().hex[:10]
    own = await create_department(db)
    foreign = await create_department(db)
    async with make_auth_client() as client:
        owner = await sign_in(client, await create_user_in(db, own, GENERAL_USER))
        member = await sign_in(client, await create_user_in(db, own, GENERAL_USER))
        # 非成員：用沒被任何測試指派過的平台角色（別的測試會指派 general_user、developer）
        outsider = await sign_in(client, await create_user_in(db, foreign, PROJECT_OWNER))
        assigned = await sign_in(client, await create_user_in(db, foreign, GENERAL_USER))
        dept_admin = await sign_in(client, await create_user_in(db, own, DEPARTMENT_ADMIN))
        foreign_admin = await sign_in(client, await create_user_in(db, foreign, DEPARTMENT_ADMIN))
        it_admin = await sign_in(client, await create_user_in(db, foreign, IT_ADMIN))
        auditor = await sign_in(client, await create_user_in(db, foreign, AUDITOR))
        nobody = await sign_in(client, await create_user_in(db, foreign))
        project = await make_project(owner, f"顯示測試 {tag}")
        assert (await add_member(owner, project["id"], member.account)).status_code == 201
        application = await application_of(owner, project)
        v1 = await make_version(db, application, created_by=owner.id)
        v2 = await make_version(db, application, created_by=owner.id)
        yield World(
            db,
            tag,
            application,
            uuid.UUID(application["id"]),
            v1,
            v2,
            owner,
            member,
            outsider,
            assigned,
            dept_admin,
            foreign_admin,
            it_admin,
            auditor,
            nobody,
        )


# ---- 1. environments ----


async def test_environments_before_any_version_deployed(world: World) -> None:
    data = (await world.owner.get(f"{APPLICATIONS}/{world.app_id}")).json()["data"]
    assert data["environments"] == {"test": None, "production": None}
    assert data["test_environment_status"] is None


async def test_environments_test_and_unpublished_production(world: World) -> None:
    await world.execute(
        update(Application).where(Application.id == world.app_id).values(test_version_id=world.v2)
    )
    await world.deploy(world.v1, status="failed", created_at=NOW - timedelta(hours=2))
    latest = await world.deploy(
        world.v2, status="succeeded", created_at=NOW - timedelta(hours=1), completed_at=NOW
    )
    data = (await world.owner.get(f"{APPLICATIONS}/{world.app_id}")).json()["data"]
    test = data["environments"]["test"]
    assert test["version_id"] == str(world.v2)
    assert test["version"] == 2
    assert test["last_deployment"]["id"] == str(latest)
    assert test["last_deployment"]["status"] == "succeeded"
    assert test["last_deployment"]["completed_at"] is not None
    assert data["environments"]["production"] is None
    # 既有的平面欄位不變
    assert data["test_version"] == 2
    assert data["test_environment_status"] == "succeeded"
    assert data["current_version"] is None
    assert data["production_environment_status"] is None


async def test_environments_production_in_detail_and_list(world: World) -> None:
    await world.execute(
        update(Application).where(Application.id == world.app_id).values(test_version_id=world.v2)
    )
    await world.publish(world.v1)
    await world.deploy(
        world.v1,
        environment="production",
        triggered_by="release",
        created_at=NOW - timedelta(days=1),
        completed_at=NOW - timedelta(days=1),
    )
    newest = await world.deploy(
        world.v2,
        environment="production",
        status="failed",
        triggered_by="auto_rollback",
        created_at=NOW - timedelta(hours=1),
        completed_at=NOW - timedelta(hours=1),
        rollback_from=world.v2,
    )
    detail = (await world.owner.get(f"{APPLICATIONS}/{world.app_id}")).json()["data"]
    production = detail["environments"]["production"]
    assert production["version_id"] == str(world.v1)
    assert production["version"] == 1
    assert production["published_at"] is not None
    assert production["last_deployment"]["id"] == str(newest)
    assert production["last_deployment"]["status"] == "failed"
    assert production["last_deployment"]["triggered_by"] == "auto_rollback"
    assert detail["environments"]["test"]["last_deployment"] is None

    listed = (await world.owner.get(APPLICATIONS, q=world.tag)).json()["data"]
    assert [item["environments"] for item in listed] == [detail["environments"]]
    assert listed[0]["current_version"] == 1


async def test_assigned_user_sees_production_data_in_list(world: World) -> None:
    await world.publish(world.v1)
    await world.deploy(world.v1, environment="production", triggered_by="release", completed_at=NOW)
    assert (await world.assigned.get(APPLICATIONS, q=world.tag)).json()["data"] == []
    await assign_role(world.db, world.application, "applicant", user_id=world.assigned.id)
    listed = (await world.assigned.get(APPLICATIONS, q=world.tag)).json()["data"]
    assert len(listed) == 1
    assert listed[0]["environments"]["production"]["version"] == 1
    assert listed[0]["environments"]["production"]["last_deployment"]["status"] == "succeeded"


async def test_list_filters_by_published(world: World) -> None:
    async def listed(**params: Any) -> list[str]:
        response = await world.owner.get(APPLICATIONS, q=world.tag, **params)
        assert response.status_code == 200, response.text
        return [item["id"] for item in response.json()["data"]]

    mine = str(world.app_id)
    assert await listed(published="false") == [mine]
    assert await listed(published="true") == []
    await world.publish(world.v1)
    assert await listed(published="true") == [mine]
    assert await listed(published="false") == []
    assert await listed() == [mine]


# ---- 2. 版本列表 ----


async def test_versions_carry_markers(world: World) -> None:
    await world.execute(
        update(AppVersion)
        .where(AppVersion.id == world.v1)
        .values(scan_status="passed", qa_status="failed", change_class="destructive")
    )
    await world.execute(
        update(Application)
        .where(Application.id == world.app_id)
        .values(test_version_id=world.v2, current_version_id=world.v2, status="published")
    )
    old = await world.release(world.v2, "rejected")
    await world.execute(
        update(ReleaseRequest)
        .where(ReleaseRequest.id == old)
        .values(created_at=NOW - timedelta(days=2))
    )
    latest = await world.release(world.v2, "deployed", decided_at=NOW)

    response = await world.owner.get(f"{APPLICATIONS}/{world.app_id}/versions")
    assert response.status_code == 200, response.text
    items = {item["version"]: item for item in response.json()["data"]}
    one, two = items[1], items[2]
    assert (one["scan_status"], one["qa_status"]) == ("passed", "failed")
    assert one["latest_release"] is None
    assert one["environments"] == []
    assert two["environments"] == ["test", "production"]
    assert two["latest_release"]["id"] == str(latest)
    assert two["latest_release"]["status"] == "deployed"
    assert two["latest_release"]["change_class"] == "code"
    assert two["latest_release"]["decided_at"] is not None

    detail = await world.owner.get(f"/api/v1/app-versions/{world.v2}")
    assert detail.json()["data"]["environments"] == ["test", "production"]


async def test_versions_environment_split(world: World) -> None:
    await world.execute(
        update(Application)
        .where(Application.id == world.app_id)
        .values(test_version_id=world.v2, current_version_id=world.v1, status="published")
    )
    items = {
        item["version"]: item
        for item in (await world.member.get(f"{APPLICATIONS}/{world.app_id}/versions")).json()[
            "data"
        ]
    }
    assert items[1]["environments"] == ["production"]
    assert items[2]["environments"] == ["test"]


# ---- 3. 部署管理中心 ----


async def _center_ids(actor: Actor, **params: Any) -> list[str]:
    response = await actor.get(DEPLOYMENTS, page_size=100, **params)
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["data"]]


async def test_deployments_center_visibility_matrix(world: World) -> None:
    deployment = str(await world.deploy(world.v1, completed_at=NOW))
    await assign_role(world.db, world.application, "applicant", user_id=world.assigned.id)
    app_filter = {"application_id": str(world.app_id)}
    for actor in (
        world.owner,
        world.member,
        world.assigned,
        world.dept_admin,
        world.it_admin,
        world.auditor,
    ):
        assert await _center_ids(actor, **app_filter) == [deployment], actor.account
    # 非成員、別部門的 Department Admin：列表裡沒有（不是 404）
    for actor in (world.outsider, world.foreign_dept_admin):
        assert await _center_ids(actor, **app_filter) == [], actor.account
    assert (await world.nobody.get(DEPLOYMENTS)).status_code == 403


async def test_deployments_center_item_shape_has_no_plan_or_log(world: World) -> None:
    release_id = await world.release(world.v2, "deployed")
    await world.deploy(
        world.v2,
        plan={"status": "applied", "operations": [{"sql": "SECRET"}]},
        log=[{"message": "SECRET LOG"}],
        completed_at=NOW,
    )
    rollback = await world.deploy(
        world.v1,
        environment="production",
        status="succeeded",
        triggered_by="auto_rollback",
        rollback_from=world.v2,
        rollback_reason="健康檢查失敗",
        release_request_id=release_id,
        started_at=NOW - timedelta(minutes=2),
        completed_at=NOW,
    )
    response = await world.auditor.get(DEPLOYMENTS, application_id=str(world.app_id))
    assert response.status_code == 200
    assert "SECRET" not in response.text
    items = {item["id"]: item for item in response.json()["data"]}
    item = items[str(rollback)]
    assert "plan" not in item
    assert "log" not in item
    assert item["application_id"] == str(world.app_id)
    assert item["application_code"] == world.application["code"]
    assert item["application_name"] == world.application["name"]
    assert item["version"] == 1
    assert item["environment"] == "production"
    assert item["triggered_by"] == "auto_rollback"
    assert item["rollback_from"] == str(world.v2)
    assert item["rollback_from_version"] == 2
    assert item["rollback_reason"] == "健康檢查失敗"
    assert item["release_request_id"] == str(release_id)
    assert item["started_at"] is not None
    assert item["completed_at"] is not None
    plain = next(it for it in items.values() if it["id"] != str(rollback))
    assert plain["rollback_from_version"] is None
    assert plain["release_request_id"] is None
    # 明細仍可看到 plan／log
    detail = await world.owner.get(f"/api/v1/deployments/{plain['id']}")
    assert detail.json()["data"]["log"] == [{"message": "SECRET LOG"}]


async def test_deployments_center_filters_and_paging(world: World) -> None:
    base = NOW - timedelta(days=10)
    test_ok = str(await world.deploy(world.v1, created_at=base))
    test_failed = str(
        await world.deploy(
            world.v1, status="failed", triggered_by="agent", created_at=base + timedelta(days=1)
        )
    )
    prod = str(
        await world.deploy(
            world.v1,
            environment="production",
            triggered_by="release",
            created_at=base + timedelta(days=2),
        )
    )
    scope = {"application_id": str(world.app_id)}
    assert await _center_ids(world.owner, **scope) == [prod, test_failed, test_ok]
    assert await _center_ids(world.owner, **scope, environment="test") == [test_failed, test_ok]
    assert await _center_ids(world.owner, **scope, environment="production") == [prod]
    assert await _center_ids(world.owner, **scope, status="failed") == [test_failed]
    assert await _center_ids(world.owner, **scope, triggered_by="release") == [prod]
    # from 含、to 不含
    window = {
        "from": (base + timedelta(days=1)).isoformat(),
        "to": (base + timedelta(days=2)).isoformat(),
    }
    assert await _center_ids(world.owner, **scope, **window) == [test_failed]

    page = await world.owner.get(DEPLOYMENTS, **scope, page_size=2, page=2)
    assert page.json()["meta"] == {"page": 2, "page_size": 2, "total": 3}
    assert [item["id"] for item in page.json()["data"]] == [test_ok]


async def test_deployments_center_validation(world: World) -> None:
    bad_range = await world.owner.get(
        DEPLOYMENTS, **{"from": "2026-12-02T00:00:00+08:00", "to": "2026-12-01T00:00:00+08:00"}
    )
    assert bad_range.status_code == 422
    assert (await world.owner.get(DEPLOYMENTS, environment="staging")).status_code == 422
    assert (await world.owner.get(DEPLOYMENTS, status="done")).status_code == 422
    # 沒帶時區的日期視為台灣時間：2026-12-01 00:00 = 2026-11-30T16:00Z
    stamp = datetime(2026, 11, 30, 16, 0, tzinfo=UTC)
    inside = str(await world.deploy(world.v1, created_at=stamp))
    before = await world.deploy(world.v1, created_at=stamp - timedelta(seconds=1))
    ids = await _center_ids(
        world.owner, application_id=str(world.app_id), **{"from": "2026-12-01", "to": "2026-12-02"}
    )
    assert ids == [inside]
    assert str(before) not in ids


async def test_deployments_center_auditor_is_read_only(world: World) -> None:
    response = await world.auditor.post(
        f"{APPLICATIONS}/{world.app_id}/deployments", {"app_version_id": str(world.v1)}
    )
    assert response.status_code in (403, 404)


# ---- 4. Dashboard ----


async def test_dashboard_fields_absent_without_visible_application(
    world: World,
) -> None:
    summary = (await world.outsider.get(SUMMARY)).json()["data"]
    for key in ("qa_pass_rate_month", "deployments_month", "rollbacks_month"):
        assert key not in summary
    visible = (await world.owner.get(SUMMARY)).json()["data"]
    assert visible["qa_pass_rate_month"] is None  # 有應用但本月沒有計入的 QA 執行
    assert visible["deployments_month"] == {"test": 0, "production": 0}
    assert visible["rollbacks_month"] == {"auto": 0, "manual": 0}


async def test_dashboard_qa_pass_rate_month_boundaries(world: World) -> None:
    start, end = month_range()
    second = timedelta(seconds=1)
    await world.qa_run("passed", start)  # 月初當下：計入
    await world.qa_run("passed", end - second)  # 月底最後一秒：計入
    await world.qa_run("failed", start + timedelta(hours=3))
    await world.qa_run("error", start + timedelta(hours=4))  # 不計入分母
    await world.qa_run("cancelled", start + timedelta(hours=5))
    await world.qa_run("passed", start - second)  # 上個月
    await world.qa_run("failed", end)  # 下個月
    await world.qa_run("failed", None)  # 還沒結束
    summary = (await world.owner.get(SUMMARY)).json()["data"]
    assert summary["qa_pass_rate_month"] == 66.7


async def test_dashboard_qa_pass_rate_rounds_one_decimal(world: World) -> None:
    start, _ = month_range()
    for _ in range(5):
        await world.qa_run("passed", start + timedelta(hours=1))
    await world.qa_run("failed", start + timedelta(hours=1))
    assert (await world.owner.get(SUMMARY)).json()["data"]["qa_pass_rate_month"] == 83.3


async def test_dashboard_deployments_and_rollbacks_month(world: World) -> None:
    start, end = month_range()
    inside = start + timedelta(hours=1)
    last_month = start - timedelta(seconds=1)
    await world.deploy(world.v1, completed_at=inside, created_at=inside)
    await world.deploy(world.v1, completed_at=start, created_at=start)
    await world.deploy(world.v1, environment="production", completed_at=inside, created_at=inside)
    await world.deploy(world.v1, status="failed", completed_at=inside, created_at=inside)
    await world.deploy(world.v1, completed_at=last_month, created_at=last_month)
    await world.deploy(
        world.v1, environment="production", completed_at=end, created_at=end - timedelta(hours=1)
    )
    # 回復：不算部署數；本月建立的才算回復數（自動與手動，含失敗）
    await world.deploy(
        world.v1,
        environment="production",
        triggered_by="auto_rollback",
        rollback_from=world.v2,
        completed_at=inside,
        created_at=inside,
    )
    await world.deploy(
        world.v1,
        status="failed",
        triggered_by="auto_rollback",
        rollback_from=world.v2,
        completed_at=inside,
        created_at=inside,
    )
    await world.deploy(
        world.v1,
        triggered_by="user",
        rollback_from=world.v2,
        completed_at=inside,
        created_at=inside,
    )
    await world.deploy(
        world.v1,
        triggered_by="auto_rollback",
        rollback_from=world.v2,
        completed_at=last_month,
        created_at=last_month,
    )
    summary = (await world.owner.get(SUMMARY)).json()["data"]
    assert summary["deployments_month"] == {"test": 2, "production": 1}
    assert summary["rollbacks_month"] == {"auto": 2, "manual": 1}


async def test_dashboard_figures_follow_visibility(world: World) -> None:
    start, _ = month_range()
    await world.deploy(world.v1, completed_at=start + timedelta(hours=1))
    await world.qa_run("passed", start + timedelta(hours=1))
    assert (await world.outsider.get(SUMMARY)).json()["data"].get("deployments_month") is None
    await assign_role(world.db, world.application, "applicant", user_id=world.assigned.id)
    for actor in (world.member, world.assigned, world.dept_admin):
        summary = (await actor.get(SUMMARY)).json()["data"]
        assert summary["deployments_month"]["test"] >= 1, actor.account
        assert summary["qa_pass_rate_month"] is not None, actor.account
    for actor in (world.auditor, world.it_admin):  # 看全部：至少包含這個應用的數字
        summary = (await actor.get(SUMMARY)).json()["data"]
        assert summary["deployments_month"]["test"] >= 1
        assert summary["qa_pass_rate_month"] is not None
