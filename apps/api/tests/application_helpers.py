"""應用版本與應用角色測試的共用輔助：直接用 service／SQL 準備資料（不透過被測 API）。"""

from __future__ import annotations

import copy
import uuid
from typing import Any

from sqlalchemy import insert, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

import jb_one_dsl
from app.models import Application, AppRoleAssignment, Deployment, User
from app.services.app_versions import create_app_version
from tests.project_helpers import Actor


def dsl_for(code: str, **app_overrides: Any) -> dict[str, Any]:
    """MVP 範例 DSL，`app.code` 改成指定的應用代碼。"""
    dsl = jb_one_dsl.mvp_example()
    dsl["app"]["code"] = code
    dsl["app"].update(app_overrides)
    return copy.deepcopy(dsl)


def generated_dsl_for(code: str, **app_overrides: Any) -> dict[str, Any]:
    """生成流程（假 Provider 交出的範例片段）會產生的 DSL：MVP 範例去掉報表（P6-e；報表留待 #72）。

    要和「AI 生成的下一版」比對 DSL 是否相同的測試用這一份當上一版。
    """
    from jb_one_agents.agents.generation.fragments import example_dsl

    dsl = example_dsl()
    dsl["app"]["code"] = code
    dsl["app"].update(app_overrides)
    return copy.deepcopy(dsl)


async def application_of(actor: Actor, project: dict[str, Any]) -> dict[str, Any]:
    response = await actor.get(f"/api/v1/projects/{project['id']}/application")
    assert response.status_code == 200, response.text
    data: dict[str, Any] = response.json()["data"]
    return data


async def make_version(
    database_url: str,
    application: dict[str, Any],
    *,
    dsl: dict[str, Any] | None = None,
    created_by: uuid.UUID | None = None,
    as_test_version: bool = False,
    status: str | None = None,
) -> uuid.UUID:
    """為應用建立一個版本並 commit；可選擇同時設為測試版本或調整狀態。"""
    engine = create_async_engine(database_url)
    try:
        async with AsyncSession(engine) as session:
            version = await create_app_version(
                session,
                uuid.UUID(application["id"]),
                dsl if dsl is not None else dsl_for(application["code"]),
                created_by=created_by,
                change_summary="測試版本",
            )
            if status is not None:
                version.status = status
            if as_test_version:
                await session.execute(
                    update(Application)
                    .where(Application.id == uuid.UUID(application["id"]))
                    .values(test_version_id=version.id)
                )
            version_id = version.id
            await session.commit()
            return version_id
    finally:
        await engine.dispose()


async def add_deployment(
    database_url: str, application: dict[str, Any], version_id: uuid.UUID, status: str
) -> None:
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                insert(Deployment).values(
                    application_id=uuid.UUID(application["id"]),
                    app_version_id=version_id,
                    environment="test",
                    status=status,
                    triggered_by="user",
                )
            )
    finally:
        await engine.dispose()


async def assign_role(
    database_url: str,
    application: dict[str, Any],
    role_code: str,
    *,
    user_id: uuid.UUID | None = None,
    department_id: uuid.UUID | None = None,
    platform_role_code: str | None = None,
    include_descendants: bool = False,
) -> None:
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                insert(AppRoleAssignment).values(
                    application_id=uuid.UUID(application["id"]),
                    role_code=role_code,
                    user_id=user_id,
                    department_id=department_id,
                    platform_role_code=platform_role_code,
                    include_descendants=include_descendants,
                )
            )
    finally:
        await engine.dispose()


async def disable_user(database_url: str, user_id: uuid.UUID) -> None:
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(update(User).where(User.id == user_id).values(status="disabled"))
    finally:
        await engine.dispose()
