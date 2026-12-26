"""外部連線（#61）測試的共用輔助：簽章、假 SMTP／PostgreSQL、假解析器、換掉 app 的 prober。"""

from __future__ import annotations

import hashlib
import hmac
import smtplib
import ssl
import uuid
from collections.abc import Callable
from typing import Any

import httpx
from fastapi import FastAPI
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import create_async_engine

from app.models import Project, User
from app.services.integration_probe import ConnectionProber
from tests.conftest import AccountFixture

CONNECTIONS = "/api/v1/integrations/connections"
PUBLIC_IP = "203.0.113.10"


def sign(secret: str, timestamp: int | str, connection_id: object, project_id: object) -> str:
    """與 internal_auth 無關的獨立實作：測試用來產生合法簽章。"""
    message = f"{timestamp}.{connection_id}.{project_id}"
    return hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()


async def create_project_row(database_url: str, owner: AccountFixture) -> uuid.UUID:
    """直接用 SQL 建立 Project（歸在 owner 的部門）。"""
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            department_id = await conn.scalar(select(User.department_id).where(User.id == owner.id))
            project_id = await conn.scalar(
                insert(Project)
                .values(
                    name=f"整合測試專案 {uuid.uuid4().hex[:8]}",
                    owner_id=owner.id,
                    department_id=department_id,
                )
                .returning(Project.id)
            )
    finally:
        await engine.dispose()
    assert isinstance(project_id, uuid.UUID)
    return project_id


def fake_resolver(ip: str = PUBLIC_IP, *, mapping: dict[str, list[str]] | None = None) -> Any:
    """假的 DNS 解析器：預設所有主機都解析成公開位址；mapping 可指定特定主機。"""
    calls: list[tuple[str, int]] = []

    async def resolver(host: str, port: int) -> list[str]:
        calls.append((host, port))
        if mapping is not None and host in mapping:
            return mapping[host]
        return [ip]

    resolver.calls = calls  # type: ignore[attr-defined]
    return resolver


class FakeSmtp:
    """記錄呼叫順序的假 SMTP；沒有 `sendmail`／`send_message`，被呼叫就是 AttributeError。"""

    def __init__(self, *, fail_login: bool = False, fail_connect: bool = False) -> None:
        self.calls: list[str] = []
        self.fail_login = fail_login
        self.fail_connect = fail_connect
        self.login_args: tuple[str, str] | None = None

    def ehlo(self) -> tuple[int, bytes]:
        self.calls.append("ehlo")
        return 250, b"ok"

    def starttls(self, *, context: ssl.SSLContext | None = None) -> tuple[int, bytes]:
        self.calls.append("starttls")
        return 220, b"ready"

    def login(self, user: str, password: str) -> tuple[int, bytes]:
        self.calls.append("login")
        self.login_args = (user, password)
        if self.fail_login:
            raise smtplib.SMTPAuthenticationError(535, b"5.7.8 authentication failed")
        return 235, b"ok"

    def quit(self) -> tuple[int, bytes]:
        self.calls.append("quit")
        return 221, b"bye"

    def close(self) -> None:
        self.calls.append("close")


class FakeSmtpFactory:
    def __init__(self, **options: bool) -> None:
        self.options = options
        self.instances: list[FakeSmtp] = []
        self.requested: list[tuple[str, int]] = []

    def __call__(self, host: str, port: int, timeout: float) -> FakeSmtp:
        self.requested.append((host, port))
        if self.options.get("fail_connect"):
            raise ConnectionRefusedError
        smtp = FakeSmtp(**{k: v for k, v in self.options.items() if k != "fail_connect"})
        self.instances.append(smtp)
        return smtp


class FakePgConnection:
    def __init__(self, value: Any = 1) -> None:
        self.value = value
        self.queries: list[str] = []
        self.closed = False

    async def fetchval(self, query: str) -> Any:
        self.queries.append(query)
        return self.value

    async def close(self) -> None:
        self.closed = True


class FakePg:
    """假的 `pg_connect`：記錄參數；`error` 指定連線時丟出的例外。"""

    def __init__(self, *, error: BaseException | None = None, value: Any = 1) -> None:
        self.error = error
        self.value = value
        self.calls: list[dict[str, Any]] = []
        self.connections: list[FakePgConnection] = []

    async def __call__(self, **kwargs: Any) -> FakePgConnection:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        connection = FakePgConnection(self.value)
        self.connections.append(connection)
        return connection


class RecordingTransport(httpx.AsyncBaseTransport):
    """依 handler 回應，並記錄收到的請求（SSRF 測試要確認「沒有送出」）。"""

    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self.handler = handler
        self.requests: list[httpx.Request] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.handler(request)


def install_prober(app: FastAPI, **fakes: Any) -> ConnectionProber:
    """把 app 的 prober 換成帶假依賴的版本；沒指定 resolver 時一律解析成公開位址。"""
    fakes.setdefault("resolver", fake_resolver())
    prober = ConnectionProber(app.state.settings, **fakes)
    app.state.integration_prober = prober
    return prober


def configure_with(**fakes: Any) -> Callable[[FastAPI], None]:
    def configure(app: FastAPI) -> None:
        install_prober(app, **fakes)

    return configure


# ---- 資料庫直讀（驗證密文與稽核，不經被測 API）----


async def fetch_connection_row(database_url: str, connection_id: str) -> Any:
    from app.models import ExternalConnection

    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as conn:
            row = (
                await conn.execute(
                    select(ExternalConnection).where(
                        ExternalConnection.id == uuid.UUID(connection_id)
                    )
                )
            ).first()
    finally:
        await engine.dispose()
    return row


async def fetch_audit(database_url: str, connection_id: str) -> list[Any]:
    from app.models import AuditLog

    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    select(AuditLog)
                    .where(
                        AuditLog.resource_type == "external_connection",
                        AuditLog.resource_id == connection_id,
                    )
                    .order_by(AuditLog.created_at, AuditLog.id)
                )
            ).all()
    finally:
        await engine.dispose()
    return list(rows)


async def create_connection_row(database_url: str) -> uuid.UUID:
    """直接寫入一條 MSSQL 連線（憑證用測試金鑰加密；測試連線直接回「尚未支援」，不需要網路）。"""
    from app.core.config import IntegrationsSettings
    from app.models import ExternalConnection
    from app.services.integration_crypto import build_cipher
    from tests.conftest import TEST_INTEGRATIONS_KEY

    connection_id = uuid.uuid4()
    cipher = build_cipher(IntegrationsSettings(integrations_encryption_key=TEST_INTEGRATIONS_KEY))
    assert cipher is not None
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                insert(ExternalConnection).values(
                    id=connection_id,
                    name=f"matrix-{connection_id.hex[:10]}",
                    encrypted_credentials=cipher.encrypt(
                        {"secret": "matrix-password-1234"}, connection_id=connection_id
                    ),
                    credential_hint="****1234",
                    type="database",
                    config={
                        "kind": "mssql",
                        "host": "mssql.example.com",
                        "port": 1433,
                        "database": "erp",
                        "username": "reader",
                        "ssl_mode": "prefer",
                    },
                )
            )
    finally:
        await engine.dispose()
    return connection_id
