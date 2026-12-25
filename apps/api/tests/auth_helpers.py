"""登入相關測試的共用輔助函式。"""

from __future__ import annotations

import uuid
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.models import AuditLog, RefreshToken
from tests.conftest import AccountFixture

LOGIN = "/api/v1/auth/login"
REFRESH = "/api/v1/auth/refresh"
LOGOUT = "/api/v1/auth/logout"
ME = "/api/v1/auth/me"
CHANGE_PASSWORD = "/api/v1/auth/change-password"
COOKIE = "jb_one_refresh"


async def login(
    client: httpx.AsyncClient,
    user: AccountFixture,
    *,
    identifier: str | None = None,
    password: str | None = None,
) -> httpx.Response:
    client.cookies.clear()
    return await client.post(
        LOGIN,
        json={
            "identifier": identifier if identifier is not None else user.employee_no,
            "password": password if password is not None else user.password,
        },
    )


def refresh_token_of(response: httpx.Response) -> str:
    token = response.cookies.get(COOKIE)
    assert token, "回應沒有設定 refresh token cookie"
    return token


def access_token_of(response: httpx.Response) -> str:
    token = response.json()["data"]["access_token"]
    assert isinstance(token, str)
    return token


async def post_with_cookie(client: httpx.AsyncClient, path: str, token: str) -> httpx.Response:
    """明確只帶指定的 refresh token（清掉 client 自動保存的 cookie）。"""
    client.cookies.clear()
    return await client.post(path, headers={"Cookie": f"{COOKIE}={token}"})


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def audit_rows(
    database_url: str, *, user_id: uuid.UUID | None = None, action: str | None = None
) -> list[AuditLog]:
    stmt = select(AuditLog).order_by(AuditLog.created_at)
    if user_id is not None:
        stmt = stmt.where(AuditLog.user_id == user_id)
    if action is not None:
        stmt = stmt.where(AuditLog.action == action)
    engine = create_async_engine(database_url)
    try:
        async with AsyncSession(engine) as session:
            return list((await session.scalars(stmt)).all())
    finally:
        await engine.dispose()


async def audit_rows_by_identifier(database_url: str, identifier: str) -> list[dict[str, Any]]:
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as conn:
            stmt = (
                select(AuditLog.action, AuditLog.details, AuditLog.request_id)
                .where(AuditLog.details["identifier"].astext == identifier.lower())
                .order_by(AuditLog.created_at)
            )
            rows = (await conn.execute(stmt)).all()
    finally:
        await engine.dispose()
    return [row._asdict() for row in rows]


async def refresh_tokens_of(database_url: str, user_id: uuid.UUID) -> list[RefreshToken]:
    stmt = (
        select(RefreshToken)
        .where(RefreshToken.user_id == user_id)
        .order_by(RefreshToken.created_at)
    )
    engine = create_async_engine(database_url)
    try:
        async with AsyncSession(engine) as session:
            return list((await session.scalars(stmt)).all())
    finally:
        await engine.dispose()
