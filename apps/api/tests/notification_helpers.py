"""通知與平台節點（#63）測試的共用輔助。

- `internal_headers`／`post_internal`：與 `internal_auth` 無關的獨立簽章實作（n8n 節點的算法）。
- `SendingSmtp`／`SendingSmtpFactory`：會「寄信」的假 SMTP（記下每封 EmailMessage）。
- `NotifyWorld`：部門樹（上層 P、下層 C）、IT Admin、P 的 Department Admin、C 裡的 Project owner
  （一般使用者）與成員、另一個部門的非成員；假 SMTP 與假 Teams webhook（RecordingTransport）
  已裝進 app 的 prober。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from email.message import EmailMessage
from typing import Any

import httpx
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.database import create_engine, create_session_factory
from app.core.permissions import DEPARTMENT_ADMIN, GENERAL_USER, IT_ADMIN
from app.models import AuditLog, NotificationDelivery
from tests.conftest import TEST_INTERNAL_SECRET, ClientFactory
from tests.integration_helpers import CONNECTIONS, FakeSmtp, RecordingTransport, install_prober
from tests.project_helpers import (
    Actor,
    add_member,
    create_department,
    create_user_in,
    make_project,
    sign_in,
)

RESOLVE = "/api/v1/automation/recipients/resolve"
RENDER = "/api/v1/notifications/render"
SEND = "/api/v1/notifications/send"
PREFERENCES = "/api/v1/me/notification-preferences"
TEAMS_URL = "https://contoso.webhook.office.com/webhookb2/test-hook-0123456789"


def invoke_url(connection_id: str) -> str:
    return f"{CONNECTIONS}/{connection_id}/invoke"


def sign_internal(secret: str, timestamp: str, method: str, path: str, body: bytes) -> str:
    digest = hashlib.sha256(body).hexdigest()
    message = f"{timestamp}.{method.upper()}.{path}.{digest}"
    return hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()


def internal_headers(
    method: str,
    path: str,
    body: bytes,
    *,
    secret: str = TEST_INTERNAL_SECRET,
    timestamp: str | None = None,
) -> dict[str, str]:
    stamp = timestamp or str(int(time.time()))
    return {
        "Content-Type": "application/json",
        "X-JB-Internal-Timestamp": stamp,
        "X-JB-Internal-Signature": sign_internal(secret, stamp, method, path, body),
    }


async def post_internal(
    client: httpx.AsyncClient,
    path: str,
    payload: dict[str, Any],
    *,
    secret: str = TEST_INTERNAL_SECRET,
    extra_headers: dict[str, str] | None = None,
) -> httpx.Response:
    raw = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    headers = internal_headers("POST", path, raw, secret=secret)
    headers.update(extra_headers or {})
    return await client.post(path, content=raw, headers=headers)


class SendingSmtp(FakeSmtp):
    def __init__(self, *, fail_send: bool = False, **options: bool) -> None:
        super().__init__(**options)
        self.fail_send = fail_send
        self.messages: list[EmailMessage] = []

    def send_message(self, message: EmailMessage) -> dict[str, Any]:
        self.calls.append("send_message")
        if self.fail_send:
            import smtplib

            raise smtplib.SMTPRecipientsRefused({message["To"]: (550, b"no such user")})
        self.messages.append(message)
        return {}


class SendingSmtpFactory:
    def __init__(self, **options: bool) -> None:
        self.options = options
        self.instances: list[SendingSmtp] = []

    def __call__(self, host: str, port: int, timeout: float) -> SendingSmtp:
        if self.options.get("fail_connect"):
            raise ConnectionRefusedError
        smtp = SendingSmtp(**{k: v for k, v in self.options.items() if k != "fail_connect"})
        self.instances.append(smtp)
        return smtp

    @property
    def messages(self) -> list[EmailMessage]:
        return [message for smtp in self.instances for message in smtp.messages]


def message_text(message: EmailMessage) -> str:
    parts: list[str] = []
    for part in message.walk():
        if part.get_content_maintype() == "text":
            parts.append(str(part.get_content()))
    return "\n".join(parts)


@dataclass
class NotifyWorld:
    database_url: str
    app: FastAPI
    client: httpx.AsyncClient
    factory: async_sessionmaker[AsyncSession]
    smtp: SendingSmtpFactory
    teams: RecordingTransport
    admin: Actor
    dept_admin: Actor
    owner: Actor
    member: Actor
    outsider: Actor
    project: dict[str, Any]
    parent_department: uuid.UUID
    child_department: uuid.UUID
    teams_status: list[int] = field(default_factory=lambda: [200])

    @property
    def project_id(self) -> str:
        return str(self.project["id"])

    def envelope(
        self,
        *,
        event_type: str = "specification.confirmed",
        actor: Actor | None = None,
        project_id: str | None = None,
    ) -> dict[str, Any]:
        project = project_id or self.project_id
        return {
            "schema_version": 1,
            "event_id": str(uuid.uuid4()),
            "event_type": event_type,
            "occurred_at": "2026-12-25T08:00:00+00:00",
            "project_id": project,
            "actor_user_id": str((actor or self.owner).id),
            "data": {
                "specification": {
                    "id": str(uuid.uuid4()),
                    "document_type": "srs",
                    "filename": "機密需求規格.md",
                    "version": 3,
                    "status": "confirmed",
                    "conversation_id": str(uuid.uuid4()),
                    "superseded_ids": [],
                },
                "project": {"id": project, "name": self.project["name"]},
                "flow_id": None,
            },
        }

    async def connection(
        self,
        kind: str = "smtp",
        *,
        allowed: bool = True,
        status: str = "active",
        config: dict[str, Any] | None = None,
        secret: str | None = None,
    ) -> str:
        defaults: dict[str, tuple[dict[str, Any], str | None]] = {
            "smtp": (
                {
                    "host": "smtp.example.com",
                    "port": 587,
                    "security": "starttls",
                    "username": "mailer",
                    "from_address": "noreply@example.com",
                },
                "smtp-password-9876",
            ),
            "teams_webhook": ({"channel_label": "IT 通知"}, TEAMS_URL),
            "http": (
                {"base_url": "https://api.example.com/v2", "auth_mode": "bearer"},
                "sk-invoke-Zx9Qw8Er7Ty6",
            ),
            "database": (
                {
                    "kind": "postgresql",
                    "host": "db.example.com",
                    "port": 5432,
                    "database": "erp",
                    "username": "reader",
                },
                "db-password-1234",
            ),
        }
        default_config, default_secret = defaults[kind]
        body: dict[str, Any] = {
            "name": f"{kind}-{uuid.uuid4().hex[:8]}",
            "type": kind,
            "config": config or default_config,
            "allowed_project_ids": [self.project_id] if allowed else [],
            "status": status,
        }
        if (secret or default_secret) is not None:
            body["secret"] = secret or default_secret
        response = await self.admin.post(CONNECTIONS, body)
        assert response.status_code == 201, response.text
        return str(response.json()["data"]["id"])

    async def deliveries(self, **filters: Any) -> list[NotificationDelivery]:
        async with self.factory() as session:
            stmt = select(NotificationDelivery).order_by(NotificationDelivery.created_at)
            for key, value in filters.items():
                stmt = stmt.where(getattr(NotificationDelivery, key) == value)
            return list((await session.scalars(stmt)).all())

    async def audits(self, action: str, resource_id: str | None = None) -> list[AuditLog]:
        async with self.factory() as session:
            stmt = select(AuditLog).where(AuditLog.action == action)
            if resource_id is not None:
                stmt = stmt.where(AuditLog.resource_id == resource_id)
            return list((await session.scalars(stmt.order_by(AuditLog.created_at))).all())


def teams_handler(world_status: list[int]) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(world_status[0], text="1")

    return handler


@asynccontextmanager
async def notify_world(
    database_url: str,
    make_auth_client: ClientFactory,
    *,
    smtp_options: dict[str, bool] | None = None,
    http_handler: Callable[[httpx.Request], httpx.Response] | None = None,
    resolver_mapping: dict[str, list[str]] | None = None,
    **settings: Any,
) -> AsyncIterator[NotifyWorld]:
    smtp = SendingSmtpFactory(**(smtp_options or {}))
    teams_status = [200]
    transport = RecordingTransport(http_handler or teams_handler(teams_status))
    captured: dict[str, FastAPI] = {}

    def configure(app: FastAPI) -> None:
        from tests.integration_helpers import fake_resolver

        install_prober(
            app,
            smtp_factory=smtp,
            smtp_ssl_factory=smtp,
            http_transport=transport,
            resolver=fake_resolver(mapping=resolver_mapping),
        )
        captured["app"] = app

    parent = await create_department(database_url)
    child = await create_department(database_url, parent_id=parent)
    other = await create_department(database_url)
    engine = create_engine(database_url)
    factory = create_session_factory(engine)
    try:
        async with make_auth_client(configure=configure, **settings) as client:
            admin = await sign_in(client, await create_user_in(database_url, parent, IT_ADMIN))
            dept_admin = await sign_in(
                client, await create_user_in(database_url, parent, DEPARTMENT_ADMIN)
            )
            owner = await sign_in(client, await create_user_in(database_url, child, GENERAL_USER))
            member = await sign_in(client, await create_user_in(database_url, child, GENERAL_USER))
            outsider = await sign_in(
                client, await create_user_in(database_url, other, GENERAL_USER)
            )
            project = await make_project(owner, f"通知專案 {uuid.uuid4().hex[:6]}")
            response = await add_member(owner, str(project["id"]), member.account)
            assert response.status_code == 201, response.text
            yield NotifyWorld(
                database_url=database_url,
                app=captured["app"],
                client=client,
                factory=factory,
                smtp=smtp,
                teams=transport,
                admin=admin,
                dept_admin=dept_admin,
                owner=owner,
                member=member,
                outsider=outsider,
                project=project,
                parent_department=parent,
                child_department=child,
                teams_status=teams_status,
            )
    finally:
        await engine.dispose()
