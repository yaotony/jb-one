"""測試連線：HTTP／SMTP／Teams／資料庫、SSRF 防護、訊息遮罩、結果寫回與稽核。"""

from __future__ import annotations

import base64
import json
import socket
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any

import asyncpg
import httpx
import pytest

from app.core.permissions import IT_ADMIN
from app.services.integration_probe import ConnectionProber, scrub_probe_message
from tests.admin_helpers import token_for
from tests.conftest import ClientFactory, build_settings, create_user
from tests.integration_helpers import (
    CONNECTIONS,
    FakePg,
    FakeSmtpFactory,
    RecordingTransport,
    configure_with,
    fake_resolver,
    fetch_audit,
    fetch_connection_row,
)

SECRET = "sk-live-Zx9Qw8Er7Ty6Ui5Op4As3Df2"
TEAMS_URL = f"https://contoso.webhook.office.com/webhookb2/{SECRET}/IncomingWebhook/x/y"


def respond(status: int, **kwargs: Any) -> Callable[[httpx.Request], httpx.Response]:
    return lambda request: httpx.Response(status, **kwargs)


def make_prober(**fakes: Any) -> ConnectionProber:
    fakes.setdefault("resolver", fake_resolver())
    return ConnectionProber(build_settings(), **fakes)


def http_config(**over: Any) -> dict[str, Any]:
    config: dict[str, Any] = {
        "base_url": "https://api.example.com/health",
        "auth_mode": "none",
        "verify_tls": True,
    }
    config.update(over)
    return config


# ---- HTTP ----


async def test_http_head_204_is_ok() -> None:
    transport = RecordingTransport(respond(204))
    result = await make_prober(http_transport=transport).probe(
        "http", http_config(), None, name="x"
    )
    assert result.ok
    assert result.message == "連線成功（HTTP 204）"
    assert result.latency_ms is not None
    assert [r.method for r in transport.requests] == ["HEAD"]


async def test_http_405_on_head_falls_back_to_get() -> None:
    transport = RecordingTransport(lambda r: httpx.Response(405 if r.method == "HEAD" else 200))
    result = await make_prober(http_transport=transport).probe(
        "http", http_config(), None, name="x"
    )
    assert result.ok
    assert [r.method for r in transport.requests] == ["HEAD", "GET"]


async def test_http_head_transport_error_falls_back_to_get() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "HEAD":
            raise httpx.RemoteProtocolError("boom")
        return httpx.Response(200)

    transport = RecordingTransport(handler)
    result = await make_prober(http_transport=transport).probe(
        "http", http_config(), None, name="x"
    )
    assert result.ok
    assert [r.method for r in transport.requests] == ["HEAD", "GET"]


@pytest.mark.parametrize("status", [401, 403])
async def test_http_auth_rejected_message(status: int) -> None:
    result = await make_prober(http_transport=RecordingTransport(respond(status))).probe(
        "http", http_config(), None, name="x"
    )
    assert not result.ok
    assert "認證被拒" in result.message
    assert f"HTTP {status}" in result.message


async def test_http_500_is_failure() -> None:
    result = await make_prober(http_transport=RecordingTransport(respond(500))).probe(
        "http", http_config(), None, name="x"
    )
    assert not result.ok
    assert "HTTP 500" in result.message


async def test_http_timeout_message() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    result = await make_prober(http_transport=RecordingTransport(handler)).probe(
        "http", http_config(), None, name="x"
    )
    assert not result.ok
    assert result.message == "連線逾時（5 秒）"


async def test_http_connect_error_is_generic() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("[Errno 111] refused")

    result = await make_prober(http_transport=RecordingTransport(handler)).probe(
        "http", http_config(), None, name="x"
    )
    assert not result.ok
    assert "無法連線" in result.message


async def test_http_redirects_are_not_followed() -> None:
    transport = RecordingTransport(
        lambda r: httpx.Response(302, headers={"Location": "http://127.0.0.1/admin"})
    )
    result = await make_prober(http_transport=transport).probe(
        "http", http_config(), None, name="x"
    )
    assert result.ok  # 3xx 視為連得到
    assert len(transport.requests) == 1
    assert str(transport.requests[0].url).startswith("https://api.example.com")


async def test_http_auth_headers() -> None:
    transport = RecordingTransport(respond(200))
    prober = make_prober(http_transport=transport)
    await prober.probe("http", http_config(auth_mode="bearer"), "tok-123", name="x")
    await prober.probe(
        "http",
        http_config(auth_mode="api_key_header", header_name="X-API-Key"),
        "key-456",
        name="x",
    )
    await prober.probe("http", http_config(auth_mode="basic", username="bob"), "pw-789", name="x")
    bearer, api_key, basic = transport.requests
    assert bearer.headers["Authorization"] == "Bearer tok-123"
    assert api_key.headers["X-API-Key"] == "key-456"
    assert "authorization" not in api_key.headers
    expected = base64.b64encode(b"bob:pw-789").decode()
    assert basic.headers["Authorization"] == f"Basic {expected}"


# ---- SSRF ----


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://127.1.2.3:8080/",
        "http://[::1]/",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::ffff:127.0.0.1]/",
        "http://[::ffff:169.254.169.254]/",
        "http://[fe80::1]/",
        "http://0.0.0.0/",
        "http://localhost:8000/",
        "http://LOCALHOST/",
        "http://foo.localhost/",
        "http://postgres:5432/",
        "http://redis/",
        "http://n8n:5678/",
        "http://api/",
    ],
)
async def test_http_ssrf_targets_are_blocked(url: str) -> None:
    transport = RecordingTransport(respond(200))
    result = await make_prober(http_transport=transport).probe(
        "http", http_config(base_url=url), None, name="x"
    )
    assert not result.ok
    assert "目標位址不允許" in result.message
    assert transport.requests == []


async def test_hostname_resolving_to_loopback_is_blocked() -> None:
    transport = RecordingTransport(respond(200))
    prober = make_prober(
        http_transport=transport,
        resolver=fake_resolver(mapping={"evil.example.com": ["127.0.0.1"]}),
    )
    result = await prober.probe(
        "http", http_config(base_url="https://evil.example.com/"), None, name="x"
    )
    assert not result.ok
    assert "目標位址不允許" in result.message
    assert transport.requests == []


async def test_any_resolved_address_in_blocked_range_blocks() -> None:
    prober = make_prober(
        http_transport=RecordingTransport(respond(200)),
        resolver=fake_resolver(mapping={"mixed.example.com": ["203.0.113.10", "169.254.169.254"]}),
    )
    result = await prober.probe(
        "http", http_config(base_url="https://mixed.example.com/"), None, name="x"
    )
    assert not result.ok


@pytest.mark.parametrize(
    "url", ["http://10.0.0.5/", "http://192.168.1.20:8080/", "http://172.16.5.4/"]
)
async def test_private_network_is_allowed(url: str) -> None:
    transport = RecordingTransport(respond(200))
    result = await make_prober(http_transport=transport).probe(
        "http", http_config(base_url=url), None, name="x"
    )
    assert result.ok
    assert len(transport.requests) == 1


async def test_unresolvable_host_message() -> None:
    async def failing(host: str, port: int) -> list[str]:
        raise socket.gaierror("nope")

    result = await make_prober(resolver=failing).probe(
        "http", http_config(base_url="https://nonexistent.example.com/"), None, name="x"
    )
    assert not result.ok
    assert result.message == "無法解析主機名稱"


async def test_ssrf_check_applies_to_smtp_teams_and_database() -> None:
    smtp = FakeSmtpFactory()
    pg = FakePg()
    transport = RecordingTransport(respond(200))
    prober = make_prober(smtp_factory=smtp, http_transport=transport, pg_connect=pg)
    smtp_result = await prober.probe(
        "smtp",
        {"host": "127.0.0.1", "port": 25, "security": "none", "from_address": "a@b.co"},
        None,
        name="x",
    )
    teams_result = await prober.probe("teams_webhook", {}, "https://169.254.169.254/hook", name="x")
    db_result = await prober.probe(
        "database",
        {"kind": "postgresql", "host": "postgres", "port": 5432, "database": "d", "username": "u"},
        "pw",
        name="x",
    )
    for result in (smtp_result, teams_result, db_result):
        assert not result.ok
        assert "目標位址不允許" in result.message
    assert smtp.requested == []
    assert transport.requests == []
    assert pg.calls == []


# ---- SMTP ----


def smtp_config(**over: Any) -> dict[str, Any]:
    config: dict[str, Any] = {
        "host": "smtp.example.com",
        "port": 587,
        "security": "starttls",
        "username": "mailer",
        "from_address": "noreply@example.com",
    }
    config.update(over)
    return config


async def test_smtp_starttls_handshake_without_sending_mail() -> None:
    factory = FakeSmtpFactory()
    result = await make_prober(smtp_factory=factory).probe(
        "smtp", smtp_config(), "smtp-pass", name="x"
    )
    assert result.ok
    [smtp] = factory.instances
    assert smtp.calls == ["ehlo", "starttls", "ehlo", "login", "quit", "close"]
    assert smtp.login_args == ("mailer", "smtp-pass")
    assert not hasattr(smtp, "sendmail")
    assert factory.requested == [("smtp.example.com", 587)]


async def test_smtp_ssl_uses_ssl_factory() -> None:
    plain, secure = FakeSmtpFactory(), FakeSmtpFactory()
    result = await make_prober(smtp_factory=plain, smtp_ssl_factory=secure).probe(
        "smtp", smtp_config(security="ssl", port=465), "pw", name="x"
    )
    assert result.ok
    assert plain.instances == []
    assert secure.instances[0].calls == ["ehlo", "login", "quit", "close"]


async def test_smtp_without_login_skips_auth() -> None:
    factory = FakeSmtpFactory()
    result = await make_prober(smtp_factory=factory).probe(
        "smtp", smtp_config(username=None, security="none"), None, name="x"
    )
    assert result.ok
    assert factory.instances[0].calls == ["ehlo", "quit", "close"]


async def test_smtp_auth_failure() -> None:
    factory = FakeSmtpFactory(fail_login=True)
    result = await make_prober(smtp_factory=factory).probe(
        "smtp", smtp_config(), "wrong-pass-xyz", name="x"
    )
    assert not result.ok
    assert "登入被拒" in result.message
    assert "wrong-pass-xyz" not in result.message
    assert factory.instances[0].calls[-1] == "close"


async def test_smtp_connection_refused() -> None:
    result = await make_prober(smtp_factory=FakeSmtpFactory(fail_connect=True)).probe(
        "smtp", smtp_config(), "pw", name="x"
    )
    assert not result.ok
    assert "無法連線" in result.message


# ---- Teams ----


async def test_teams_posts_test_message() -> None:
    transport = RecordingTransport(respond(200, text="1"))
    result = await make_prober(http_transport=transport).probe(
        "teams_webhook", {"channel_label": "IT"}, TEAMS_URL, name="IT 通知"
    )
    assert result.ok
    [request] = transport.requests
    assert request.method == "POST"
    assert str(request.url) == TEAMS_URL
    body = json.loads(request.content)
    assert "jb-one 測試訊息" in body["text"]
    assert "IT 通知" in body["text"]
    assert SECRET not in result.message
    assert "webhook" not in result.message.lower()


async def test_teams_non_2xx_is_failure_without_leaking_url() -> None:
    result = await make_prober(http_transport=RecordingTransport(respond(500))).probe(
        "teams_webhook", {}, TEAMS_URL, name="x"
    )
    assert not result.ok
    assert "HTTP 500" in result.message
    assert SECRET not in result.message


async def test_teams_requires_https() -> None:
    transport = RecordingTransport(respond(200))
    result = await make_prober(http_transport=transport).probe(
        "teams_webhook", {}, "http://x.webhook.office.com/abc", name="x"
    )
    assert not result.ok
    assert transport.requests == []


# ---- 資料庫 ----


def db_config(**over: Any) -> dict[str, Any]:
    config: dict[str, Any] = {
        "kind": "postgresql",
        "host": "db.example.com",
        "port": 5432,
        "database": "app",
        "username": "reader",
        "ssl_mode": "prefer",
    }
    config.update(over)
    return config


async def test_database_select_1_ok_and_closes() -> None:
    pg = FakePg()
    result = await make_prober(pg_connect=pg).probe("database", db_config(), "db-pass", name="x")
    assert result.ok
    [call] = pg.calls
    assert call["host"] == "db.example.com"
    assert call["port"] == 5432
    assert call["user"] == "reader"
    assert call["password"] == "db-pass"
    assert call["database"] == "app"
    assert call["ssl"] == "prefer"
    assert pg.connections[0].queries == ["SELECT 1"]
    assert pg.connections[0].closed


@pytest.mark.parametrize(
    ("mode", "expected"), [("disable", False), ("prefer", "prefer"), ("require", "require")]
)
async def test_database_ssl_mode_mapping(mode: str, expected: object) -> None:
    pg = FakePg()
    await make_prober(pg_connect=pg).probe("database", db_config(ssl_mode=mode), "pw", name="x")
    assert pg.calls[0]["ssl"] == expected


async def test_database_connection_error_hides_password() -> None:
    pg = FakePg(error=OSError("connect failed password=db-pass-777"))
    result = await make_prober(pg_connect=pg).probe(
        "database", db_config(), "db-pass-777", name="x"
    )
    assert not result.ok
    assert "db-pass-777" not in result.message


async def test_database_invalid_password() -> None:
    pg = FakePg(error=asyncpg.InvalidPasswordError("password authentication failed"))
    result = await make_prober(pg_connect=pg).probe("database", db_config(), "pw-1234", name="x")
    assert not result.ok
    assert "密碼被拒" in result.message


async def test_database_unexpected_value_is_failure() -> None:
    result = await make_prober(pg_connect=FakePg(value=0)).probe(
        "database", db_config(), "pw", name="x"
    )
    assert not result.ok


async def test_mssql_is_not_supported_and_never_connects() -> None:
    pg = FakePg()
    resolver = fake_resolver()
    result = await make_prober(pg_connect=pg, resolver=resolver).probe(
        "database", db_config(kind="mssql", port=1433), "pw", name="x"
    )
    assert not result.ok
    assert "尚未支援" in result.message
    assert pg.calls == []
    assert resolver.calls == []


# ---- 訊息遮罩 ----


def test_scrub_probe_message() -> None:
    assert scrub_probe_message("失敗 abcd1234 了", "abcd1234") == "失敗 [已遮蔽] 了"
    assert scrub_probe_message("失敗 abc 了", "abc") == "失敗 abc 了"  # 太短不處理
    assert "hunter2pass" not in scrub_probe_message("postgresql://u:hunter2pass@h/d 連不上", None)


async def test_probe_never_raises_and_scrubs_unexpected_errors() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("boom with secret-token-ABCDEFGH")

    result = await make_prober(http_transport=RecordingTransport(handler)).probe(
        "http", http_config(auth_mode="bearer"), "secret-token-ABCDEFGH", name="x"
    )
    assert not result.ok
    assert "secret-token-ABCDEFGH" not in result.message


# ---- API：結果寫回與稽核 ----


@pytest.fixture
async def api(
    make_auth_client: ClientFactory, migrated_database: str
) -> AsyncIterator[tuple[httpx.AsyncClient, dict[str, str], str, RecordingTransport]]:
    transport = RecordingTransport(respond(204))
    admin = await create_user(migrated_database, roles=(IT_ADMIN,))
    async with make_auth_client(configure=configure_with(http_transport=transport)) as client:
        yield client, await token_for(client, admin), migrated_database, transport


@pytest.mark.integration
async def test_test_endpoint_writes_back_result_and_audit(
    api: tuple[httpx.AsyncClient, dict[str, str], str, RecordingTransport],
) -> None:
    client, headers, database_url, transport = api
    created = await client.post(
        CONNECTIONS,
        headers=headers,
        json={
            "name": f"probe-{uuid.uuid4().hex[:8]}",
            "type": "http",
            "config": {"base_url": "https://api.example.com/", "auth_mode": "bearer"},
            "secret": SECRET,
            "status": "disabled",  # 停用中也可以測試
        },
    )
    connection_id = created.json()["data"]["id"]

    response = await client.post(f"{CONNECTIONS}/{connection_id}/test", headers=headers)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["ok"] is True
    assert data["message"] == "連線成功（HTTP 204）"
    assert data["tested_at"]
    assert transport.requests[0].headers["Authorization"] == f"Bearer {SECRET}"

    row = await fetch_connection_row(database_url, connection_id)
    assert row.last_test_ok is True
    assert row.last_test_message == "連線成功（HTTP 204）"
    assert row.last_tested_at is not None
    fetched = await client.get(f"{CONNECTIONS}/{connection_id}", headers=headers)
    assert fetched.json()["data"]["last_test_ok"] is True

    transport.handler = respond(401)
    failed = await client.post(f"{CONNECTIONS}/{connection_id}/test", headers=headers)
    assert failed.status_code == 200
    assert failed.json()["data"]["ok"] is False
    assert "認證被拒" in failed.json()["data"]["message"]
    row = await fetch_connection_row(database_url, connection_id)
    assert row.last_test_ok is False

    audits = [a for a in await fetch_audit(database_url, connection_id) if "tested" in a.action]
    assert len(audits) == 2
    assert audits[0].details["ok"] is True
    assert audits[1].details["ok"] is False
    assert SECRET not in json.dumps([a.details for a in audits])


@pytest.mark.integration
async def test_test_endpoint_for_missing_connection_is_404(
    api: tuple[httpx.AsyncClient, dict[str, str], str, RecordingTransport],
) -> None:
    client, headers, _, _ = api
    response = await client.post(f"{CONNECTIONS}/{uuid.uuid4()}/test", headers=headers)
    assert response.status_code == 404
