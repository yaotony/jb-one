"""發布申請測試的共用輔助（P5-e2 #77）：在 `production_helpers.World` 之上加成員、核准者與查詢。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.permissions import AUDITOR, GENERAL_USER, IT_ADMIN
from app.models import (
    Application,
    AppVersion,
    AuditLog,
    Deployment,
    EventOutbox,
    Notification,
    Project,
    ReleaseApproval,
    ReleaseRequest,
)
from tests.application_helpers import dsl_for
from tests.production_helpers import API, World
from tests.project_helpers import Actor, add_member, create_user_in, sign_in


@dataclass
class ReleaseWorld:
    w: World
    member: Actor  # Project 一般成員
    it_admin2: Actor  # 第二位 IT Admin（不是 Project 成員）
    auditor: Actor

    @property
    def owner(self) -> Actor:
        return self.w.owner

    @property
    def it_admin(self) -> Actor:
        return self.w.it_admin

    @property
    def outsider(self) -> Actor:
        assert self.w.outsider is not None
        return self.w.outsider

    @property
    def url(self) -> str:
        return self.w.url

    @property
    def app_id(self) -> uuid.UUID:
        return self.w.application_id

    @property
    def releases_url(self) -> str:
        return f"{API}/applications/{self.app_id}/releases"

    # ---- 資料準備 ----

    def w_dsl(self) -> dict[str, Any]:
        return dsl_for(self.w.code)

    async def _execute(self, statement: Any) -> None:
        engine = create_async_engine(self.url)
        try:
            async with engine.begin() as conn:
                await conn.execute(statement)
        finally:
            await engine.dispose()

    async def set_version(self, version_id: uuid.UUID, **values: Any) -> None:
        await self._execute(update(AppVersion).where(AppVersion.id == version_id).values(**values))

    async def set_application(self, **values: Any) -> None:
        await self._execute(
            update(Application).where(Application.id == self.app_id).values(**values)
        )

    async def set_project(self, **values: Any) -> None:
        await self._execute(
            update(Project).where(Project.id == uuid.UUID(self.w.project["id"])).values(**values)
        )

    async def mark_tested(self, version_id: uuid.UUID, status: str = "succeeded") -> None:
        """設成測試版本，並補一筆測試環境部署（不經 runtime；發布閘門只看紀錄）。"""
        if status == "succeeded":
            await self.set_application(test_version_id=version_id)
        await self._execute(
            insert(Deployment).values(
                application_id=self.app_id,
                app_version_id=version_id,
                environment="test",
                status=status,
                triggered_by="user",
            )
        )

    async def tested_version(self, *, qa_status: str = "passed", **kwargs: Any) -> uuid.UUID:
        """測試環境部署成功、QA 通過的版本（P5-b1 #75 起發布閘門預設要求 QA 通過）。"""
        version_id = await self.w.version(**kwargs)
        await self.mark_tested(version_id)
        values: dict[str, Any] = {"qa_status": qa_status}
        if kwargs.get("service_seed") is not None:
            values["scan_status"] = "passed"
        await self.set_version(version_id, **values)
        return version_id

    # ---- API ----

    async def request(
        self, actor: Actor, version_id: uuid.UUID, note: str | None = None
    ) -> httpx.Response:
        body: dict[str, Any] = {"version_id": str(version_id)}
        if note is not None:
            body["note"] = note
        with self.w.worker():
            return await actor.post(self.releases_url, body)

    async def approve(
        self, actor: Actor, release_id: str, comment: str | None = None
    ) -> httpx.Response:
        body = {} if comment is None else {"comment": comment}
        with self.w.worker():
            return await actor.post(f"{API}/releases/{release_id}/approve", body)

    async def reject(self, actor: Actor, release_id: str, comment: str) -> httpx.Response:
        return await actor.post(f"{API}/releases/{release_id}/reject", {"comment": comment})

    async def cancel(self, actor: Actor, release_id: str) -> httpx.Response:
        return await actor.post(f"{API}/releases/{release_id}/cancel", {})

    async def detail(self, actor: Actor, release_id: str) -> httpx.Response:
        return await actor.get(f"{API}/releases/{release_id}")

    async def publish(self, version_id: uuid.UUID) -> dict[str, Any]:
        """Project owner 申請 dsl_only（自動通過並部署）；回傳申請明細。"""
        response = await self.request(self.owner, version_id)
        assert response.status_code == 201, response.text
        data: dict[str, Any] = response.json()["data"]
        assert data["status"] == "deployed", data
        return data

    # ---- 查詢 ----

    async def row(self, release_id: str) -> ReleaseRequest:
        engine = create_async_engine(self.url)
        try:
            async with AsyncSession(engine) as session:
                release = await session.get(ReleaseRequest, uuid.UUID(release_id))
                assert release is not None
                return release
        finally:
            await engine.dispose()

    async def approvals(self, release_id: str) -> list[ReleaseApproval]:
        engine = create_async_engine(self.url)
        try:
            async with AsyncSession(engine) as session:
                return list(
                    (
                        await session.scalars(
                            select(ReleaseApproval)
                            .where(ReleaseApproval.release_request_id == uuid.UUID(release_id))
                            .order_by(ReleaseApproval.created_at)
                        )
                    ).all()
                )
        finally:
            await engine.dispose()

    async def notifications(self, actor: Actor) -> list[Notification]:
        engine = create_async_engine(self.url)
        try:
            async with AsyncSession(engine) as session:
                return list(
                    (
                        await session.scalars(
                            select(Notification)
                            .where(Notification.user_id == actor.id)
                            .order_by(Notification.created_at)
                        )
                    ).all()
                )
        finally:
            await engine.dispose()

    async def outbox(self, event_type: str) -> list[EventOutbox]:
        engine = create_async_engine(self.url)
        try:
            async with AsyncSession(engine) as session:
                return list(
                    (
                        await session.scalars(
                            select(EventOutbox)
                            .where(
                                EventOutbox.event_type == event_type,
                                EventOutbox.target_flow_id.is_(None),
                                EventOutbox.project_id == uuid.UUID(self.w.project["id"]),
                            )
                            .order_by(EventOutbox.occurred_at)
                        )
                    ).all()
                )
        finally:
            await engine.dispose()

    async def release_audits(self, release_id: str) -> list[AuditLog]:
        engine = create_async_engine(self.url)
        try:
            async with AsyncSession(engine) as session:
                return list(
                    (
                        await session.scalars(
                            select(AuditLog)
                            .where(
                                AuditLog.resource_type == "release_request",
                                AuditLog.resource_id == release_id,
                            )
                            .order_by(AuditLog.created_at, AuditLog.id)
                        )
                    ).all()
                )
        finally:
            await engine.dispose()


async def make_release_world(w: World) -> ReleaseWorld:
    assert w.department_id is not None
    client = w.owner.client
    member_account = await create_user_in(w.url, w.department_id, GENERAL_USER)
    response = await add_member(w.owner, w.project["id"], member_account)
    assert response.status_code in (200, 201), response.text
    member = await sign_in(client, member_account)
    it_admin2 = await sign_in(client, await create_user_in(w.url, w.department_id, IT_ADMIN))
    auditor = await sign_in(client, await create_user_in(w.url, w.department_id, AUDITOR))
    return ReleaseWorld(w, member, it_admin2, auditor)


async def make_owner(rw: ReleaseWorld, actor: Actor) -> None:
    """把使用者加成 Project 的 owner 成員。"""
    response = await add_member(rw.owner, rw.w.project["id"], actor.account, role="owner")
    assert response.status_code in (200, 201), response.text
