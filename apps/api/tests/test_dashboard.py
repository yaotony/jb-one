"""`/api/v1/dashboard/summary`：projects_count 依可見性不同；非管理者沒有 users_count。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.permissions import (
    AUDITOR,
    DEPARTMENT_ADMIN,
    DEVELOPER,
    GENERAL_USER,
    IT_ADMIN,
    PROJECT_OWNER,
    SYSTEM_ADMIN,
)
from app.models import User
from tests.conftest import ClientFactory
from tests.incident_helpers import alert, ops_configure, post_alerts, reset_ops, unique_target
from tests.project_helpers import (
    PROJECTS,
    SUMMARY,
    Actor,
    add_member,
    create_department,
    create_user_in,
    make_project,
    sign_in,
)
from tests.task_seed import seed_task

pytestmark = pytest.mark.integration


async def _summary(actor: Actor) -> dict[str, Any]:
    response = await actor.get(SUMMARY)
    assert response.status_code == 200, response.text
    body = response.json()
    # 前端 api-client 以 `success === true` 判斷格式；exclude_unset 不能把它剔掉
    assert body["success"] is True and "meta" in body, body
    data: dict[str, Any] = body["data"]
    return data


async def test_requires_login(make_auth_client: ClientFactory) -> None:
    async with make_auth_client() as client:
        assert (await client.get(SUMMARY)).status_code == 401


async def test_projects_count_follows_visibility(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    db = migrated_database
    root = await create_department(db)
    child = await create_department(db, parent_id=root)
    other = await create_department(db)
    async with make_auth_client() as client:
        owner = await sign_in(client, await create_user_in(db, root, GENERAL_USER))
        outsider = await sign_in(client, await create_user_in(db, root, GENERAL_USER))
        child_user = await sign_in(client, await create_user_in(db, child, GENERAL_USER))
        other_user = await sign_in(client, await create_user_in(db, other, GENERAL_USER))
        dept_admin = await sign_in(client, await create_user_in(db, root, DEPARTMENT_ADMIN))
        admin = await sign_in(client, await create_user_in(db, other, SYSTEM_ADMIN))

        admin_before = (await _summary(admin))["projects_count"]
        # P5-f（#78）的三個應用數字依「看得到的應用」出現；共用的測試資料庫裡別的測試可能指派過
        # general_user 角色，所以這裡只比對原有的欄位
        figures = {"qa_pass_rate_month", "deployments_month", "rollbacks_month"}
        before = {k: v for k, v in (await _summary(owner)).items() if k not in figures}
        assert before == {
            "projects_count": 0,
            "ai_tasks_running": 0,
            "conversations_waiting_me": 0,
        }

        first = await make_project(owner, "專案一")
        await make_project(owner, "專案二")
        await make_project(child_user, "子部門專案")
        await make_project(other_user, "他部門專案")

        assert (await _summary(owner))["projects_count"] == 2
        assert (await _summary(outsider))["projects_count"] == 0
        assert (await _summary(child_user))["projects_count"] == 1
        assert (await _summary(dept_admin))["projects_count"] == 3  # root 樹：2 ＋ 1
        assert (await _summary(admin))["projects_count"] == admin_before + 4

        # 加入成員後數字增加；封存後減少（封存不計入）
        assert (await add_member(owner, str(first["id"]), outsider.account)).status_code == 201
        assert (await _summary(outsider))["projects_count"] == 1
        await owner.delete(f"{PROJECTS}/{first['id']}")
        assert (await _summary(outsider))["projects_count"] == 0
        assert (await _summary(owner))["projects_count"] == 1


async def test_users_count_only_for_administrators(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    db = migrated_database
    root = await create_department(db)
    other = await create_department(db)
    async with make_auth_client() as client:
        await create_user_in(db, root, GENERAL_USER)  # 讓 root 部門有 2 位以上
        general = await sign_in(client, await create_user_in(db, root, GENERAL_USER))
        developer = await sign_in(client, await create_user_in(db, root, DEVELOPER))
        project_owner = await sign_in(client, await create_user_in(db, root, PROJECT_OWNER))
        dept_admin = await sign_in(client, await create_user_in(db, root, DEPARTMENT_ADMIN))
        await create_user_in(db, other, GENERAL_USER)  # 不在 root 樹，dept_admin 不該算到
        admin = await sign_in(client, await create_user_in(db, other, SYSTEM_ADMIN))
        it_admin = await sign_in(client, await create_user_in(db, other, IT_ADMIN))
        auditor = await sign_in(client, await create_user_in(db, other, AUDITOR))

        # 一般使用者、Developer、Project Owner：欄位不存在（不是 null）
        for actor in (general, developer, project_owner):
            assert "users_count" not in await _summary(actor)

        engine = create_async_engine(db)
        try:
            async with engine.connect() as conn:
                total = await conn.scalar(
                    select(func.count()).select_from(User).where(User.status == "active")
                )
        finally:
            await engine.dispose()
        assert total is not None
        for actor in (admin, it_admin, auditor):
            assert (await _summary(actor))["users_count"] >= total  # 測試期間其他人可能新增

        # Department Admin 只算自己的部門樹：root 內共 5 位（含額外建立的 1 位與本人）
        assert (await _summary(dept_admin))["users_count"] == 5


_ADMIN_AI_FIELDS = {"ai_cost_month_twd", "ai_budget_pct", "ai_tasks_7d"}


async def test_ai_figures_for_members_follow_visibility_and_membership(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    db = migrated_database
    dept = await create_department(db)
    async with make_auth_client() as client:
        owner = await sign_in(client, await create_user_in(db, dept, GENERAL_USER))
        member = await sign_in(client, await create_user_in(db, dept, GENERAL_USER))
        outsider = await sign_in(client, await create_user_in(db, dept, GENERAL_USER))
        project = await make_project(owner, "AI 數字專案")
        other_project = await make_project(outsider, "別人的專案")
        assert (await add_member(owner, str(project["id"]), member.account)).status_code == 201
        pid = uuid.UUID(str(project["id"]))
        other_id = uuid.UUID(str(other_project["id"]))

        # 我看得到的專案：queued＋running 算進行中；waiting_user、succeeded 不算
        for status in ("queued", "running", "waiting_user", "succeeded", "failed"):
            await seed_task(db, project_id=pid, created_by=owner.id, status=status)
        await seed_task(db, project_id=other_id, created_by=outsider.id, status="running")
        # 等待我回覆的對話：我是成員且對話 waiting_user（只算一次，與任務數無關）
        await seed_task(
            db,
            project_id=pid,
            created_by=owner.id,
            status="waiting_user",
            conversation_status="waiting_user",
        )
        await seed_task(
            db,
            project_id=other_id,
            created_by=outsider.id,
            status="waiting_user",
            conversation_status="waiting_user",
        )

        owner_summary = await _summary(owner)
        member_summary = await _summary(member)
        outsider_summary = await _summary(outsider)
        assert (owner_summary["ai_tasks_running"], owner_summary["conversations_waiting_me"]) == (
            2,
            1,
        )
        assert (member_summary["ai_tasks_running"], member_summary["conversations_waiting_me"]) == (
            2,
            1,
        )
        assert (
            outsider_summary["ai_tasks_running"],
            outsider_summary["conversations_waiting_me"],
        ) == (
            1,
            1,
        )
        # 一般成員沒有管理者欄位（欄位不存在，不是 null）
        for summary in (owner_summary, member_summary, outsider_summary):
            assert not (_ADMIN_AI_FIELDS & summary.keys())


async def test_ai_admin_figures_only_for_usage_readers(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    db = migrated_database
    dept = await create_department(db)
    async with make_auth_client() as client:
        member = await sign_in(client, await create_user_in(db, dept, GENERAL_USER))
        dept_admin = await sign_in(client, await create_user_in(db, dept, DEPARTMENT_ADMIN))
        admin = await sign_in(client, await create_user_in(db, dept, IT_ADMIN))
        auditor = await sign_in(client, await create_user_in(db, dept, AUDITOR))
        project = await make_project(member, "管理者數字專案")
        pid = uuid.UUID(str(project["id"]))

        before = (await _summary(admin))["ai_tasks_7d"]
        now = datetime.now(UTC)
        for status, completed in (
            ("succeeded", now - timedelta(days=1)),
            ("succeeded", now - timedelta(days=6)),
            ("failed", now - timedelta(hours=2)),
            ("succeeded", now - timedelta(days=8)),  # 超過 7 日不算
            ("cancelled", now - timedelta(hours=1)),  # 取消不算成功也不算失敗
        ):
            await seed_task(
                db, project_id=pid, created_by=member.id, status=status, completed_at=completed
            )

        for actor in (admin, auditor):
            summary = await _summary(actor)
            assert summary.keys() >= _ADMIN_AI_FIELDS
            assert isinstance(summary["ai_cost_month_twd"], float)
            assert isinstance(summary["ai_budget_pct"], float)
        after = (await _summary(admin))["ai_tasks_7d"]
        assert after["succeeded"] - before["succeeded"] == 2
        assert after["failed"] - before["failed"] == 1
        for actor in (member, dept_admin):
            assert not (_ADMIN_AI_FIELDS & (await _summary(actor)).keys())


async def test_open_incidents_only_for_incident_readers(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    """未關閉異常數（依嚴重度）：只有 ops.incidents.read；0 筆也回，沒權限整個欄位不出現（#56）。"""
    db = migrated_database
    dept = await create_department(db)
    await reset_ops(db)
    async with make_auth_client(ops_configure()) as client:
        member = await sign_in(client, await create_user_in(db, dept, GENERAL_USER))
        dept_admin = await sign_in(client, await create_user_in(db, dept, DEPARTMENT_ADMIN))
        admin = await sign_in(client, await create_user_in(db, dept, IT_ADMIN))
        auditor = await sign_in(client, await create_user_in(db, dept, AUDITOR))

        zero = {"open_total": 0, "by_severity": {"critical": 0, "high": 0, "medium": 0, "low": 0}}
        for actor in (admin, auditor):
            assert (await _summary(actor))["open_incidents"] == zero

        response = await post_alerts(client, alert("queue_backlog", target=unique_target("dash")))
        assert response.status_code == 200, response.text
        for actor in (admin, auditor):
            counts = (await _summary(actor))["open_incidents"]
            assert counts["open_total"] == 1
            assert sum(counts["by_severity"].values()) == 1

        for actor in (member, dept_admin):
            assert "open_incidents" not in await _summary(actor)
