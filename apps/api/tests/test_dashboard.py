"""`/api/v1/dashboard/summary`：projects_count 依可見性不同；非管理者沒有 users_count。"""

from __future__ import annotations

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

pytestmark = pytest.mark.integration


async def _summary(actor: Actor) -> dict[str, int]:
    response = await actor.get(SUMMARY)
    assert response.status_code == 200, response.text
    data: dict[str, int] = response.json()["data"]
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
        assert await _summary(owner) == {"projects_count": 0}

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
