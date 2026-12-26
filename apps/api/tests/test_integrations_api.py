"""`/api/v1/integrations/connections` 管理端點：建立／修改／刪除／篩選／稽核／不外洩憑證。"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.permissions import IT_ADMIN
from app.services.log_sanitizer import sanitize_value, scrub_secrets
from tests.admin_helpers import token_for
from tests.conftest import AccountFixture, ClientFactory, create_user
from tests.integration_helpers import (
    CONNECTIONS,
    create_project_row,
    fetch_audit,
    fetch_connection_row,
)

pytestmark = pytest.mark.integration

SECRET = "sk-live-Zx9Qw8Er7Ty6Ui5Op4As3Df2"
OTHER_SECRET = "rotated-Aa1Bb2Cc3Dd4Ee5Ff6Gg7Hh8"


@dataclass
class Ctx:
    client: httpx.AsyncClient
    headers: dict[str, str]
    database_url: str
    admin: AccountFixture
    seen: list[str]  # 所有回應的原文，最後檢查不含 secret

    async def call(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        response = await self.client.request(method, path, headers=self.headers, **kwargs)
        self.seen.append(response.text)
        return response

    async def create(self, body: dict[str, Any]) -> httpx.Response:
        return await self.call("POST", CONNECTIONS, json=body)

    async def create_ok(self, body: dict[str, Any]) -> dict[str, Any]:
        response = await self.create(body)
        assert response.status_code == 201, response.text
        data: dict[str, Any] = response.json()["data"]
        return data


@pytest.fixture
async def ctx(make_auth_client: ClientFactory, migrated_database: str) -> AsyncIterator[Ctx]:
    admin = await create_user(migrated_database, roles=(IT_ADMIN,))
    async with make_auth_client() as client:
        headers = await token_for(client, admin)
        seen: list[str] = []
        yield Ctx(client, headers, migrated_database, admin, seen)
    for text_ in seen:
        assert SECRET not in text_
        assert OTHER_SECRET not in text_


def name(label: str = "conn") -> str:
    return f"{label}-{uuid.uuid4().hex[:10]}"


def http_body(**over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": name("http"),
        "type": "http",
        "config": {"base_url": "https://api.example.com/v1", "auth_mode": "bearer"},
        "secret": SECRET,
    }
    body.update(over)
    return body


def smtp_body(**over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": name("smtp"),
        "type": "smtp",
        "config": {
            "host": "smtp.example.com",
            "port": 587,
            "security": "starttls",
            "username": "mailer",
            "from_address": "noreply@example.com",
        },
        "secret": SECRET,
    }
    body.update(over)
    return body


def teams_body(**over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": name("teams"),
        "type": "teams_webhook",
        "config": {"channel_label": "IT 通知"},
        "secret": f"https://contoso.webhook.office.com/webhookb2/{SECRET}",
    }
    body.update(over)
    return body


def database_body(**over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": name("db"),
        "type": "database",
        "config": {
            "kind": "postgresql",
            "host": "db.example.com",
            "port": 5432,
            "database": "app",
            "username": "reader",
            "ssl_mode": "require",
        },
        "secret": SECRET,
    }
    body.update(over)
    return body


# ---- 建立 ----


async def test_create_each_type(ctx: Ctx) -> None:
    http = await ctx.create_ok(http_body())
    smtp = await ctx.create_ok(smtp_body())
    teams = await ctx.create_ok(teams_body())
    database = await ctx.create_ok(database_body())

    for item in (http, smtp, teams, database):
        assert item["credentials_set"] is True
        assert item["status"] == "active"
        assert item["allowed_project_ids"] == []
        assert item["created_by"] == str(ctx.admin.id)
        assert "secret" not in item
        assert "encrypted_credentials" not in item
    assert http["credential_hint"] == "****3Df2"
    assert (
        teams["credential_hint"] == f"****{teams_body()['secret'][-4:]}"[:0] + "****" + SECRET[-4:]
    )
    assert http["config"]["verify_tls"] is True
    assert smtp["config"]["security"] == "starttls"
    assert database["config"]["ssl_mode"] == "require"


async def test_smtp_without_username_has_no_credentials(ctx: Ctx) -> None:
    body = smtp_body()
    body["config"].pop("username")
    del body["secret"]
    item = await ctx.create_ok(body)
    assert item["credentials_set"] is False
    assert item["credential_hint"] is None


async def test_http_without_auth_has_no_credentials(ctx: Ctx) -> None:
    item = await ctx.create_ok(
        http_body(
            config={"base_url": "http://intranet.local/api", "auth_mode": "none"}, secret=None
        )
    )
    assert item["credentials_set"] is False


async def test_ciphertext_in_database_has_no_plaintext(ctx: Ctx) -> None:
    item = await ctx.create_ok(http_body())
    row = await fetch_connection_row(ctx.database_url, item["id"])
    assert row.encrypted_credentials.startswith("v1.")
    assert SECRET not in row.encrypted_credentials
    assert SECRET not in json.dumps(row.config)
    assert row.credential_hint == "****3Df2"
    assert SECRET not in (row.credential_hint or "")


async def test_get_and_list_never_return_credentials(ctx: Ctx) -> None:
    item = await ctx.create_ok(http_body())
    one = await ctx.call("GET", f"{CONNECTIONS}/{item['id']}")
    assert one.status_code == 200
    listing = await ctx.call("GET", CONNECTIONS)
    assert listing.status_code == 200
    assert item["id"] in {c["id"] for c in listing.json()["data"]}
    assert listing.json()["meta"]["total"] == len(listing.json()["data"])
    names = [c["name"].lower() for c in listing.json()["data"]]
    assert names == sorted(names)


@pytest.mark.parametrize(
    ("body", "field"),
    [
        (http_body(secret=None), "secret"),
        (smtp_body(secret=None), "secret"),
        (teams_body(secret=None), "secret"),
        (database_body(secret=None), "secret"),
        (
            http_body(
                config={"base_url": "https://a.example.com", "auth_mode": "none"},
            ),
            "secret",
        ),
        (
            http_body(config={"base_url": "https://a.example.com", "auth_mode": "api_key_header"}),
            "config",
        ),
        (
            http_body(config={"base_url": "https://a.example.com", "auth_mode": "basic"}),
            "config",
        ),
        (http_body(config={"base_url": "ftp://a.example.com"}), "config"),
        (http_body(config={"base_url": "https://u:p@a.example.com"}), "config"),
        (http_body(config={"base_url": "https://a.example.com/#frag"}), "config"),
        (http_body(secret=""), "secret"),
        (http_body(name="   "), "name"),
        (http_body(type="ftp"), "type"),
    ],
)
async def test_create_validation_errors(ctx: Ctx, body: dict[str, Any], field: str) -> None:
    response = await ctx.create(body)
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert any(field in detail["loc"] for detail in response.json()["error"]["details"])
    assert "input" not in response.text


async def test_unknown_config_key_password_is_rejected_without_echo(ctx: Ctx) -> None:
    config = {"base_url": "https://a.example.com", "auth_mode": "bearer", "password": OTHER_SECRET}
    response = await ctx.create(http_body(config=config))
    assert response.status_code == 422
    assert ["body", "config", "password"] in [d["loc"] for d in response.json()["error"]["details"]]
    assert OTHER_SECRET not in response.text


async def test_teams_secret_must_be_https(ctx: Ctx) -> None:
    response = await ctx.create(teams_body(secret=f"http://x.webhook.office.com/{SECRET}"))
    assert response.status_code == 422
    assert SECRET not in response.text


async def test_duplicate_name_is_case_insensitive(ctx: Ctx) -> None:
    unique = name("Dup")
    await ctx.create_ok(http_body(name=unique))
    response = await ctx.create(http_body(name=unique.upper()))
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "CONFLICT"


async def test_unknown_project_is_422_and_lists_id(ctx: Ctx) -> None:
    missing = str(uuid.uuid4())
    response = await ctx.create(http_body(allowed_project_ids=[missing]))
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert missing in response.text


async def test_allowed_project_ids_are_deduplicated(ctx: Ctx) -> None:
    project = await create_project_row(ctx.database_url, ctx.admin)
    item = await ctx.create_ok(http_body(allowed_project_ids=[str(project), str(project)]))
    assert item["allowed_project_ids"] == [str(project)]


# ---- 修改 ----


async def test_patch_without_secret_keeps_ciphertext(ctx: Ctx) -> None:
    item = await ctx.create_ok(http_body())
    before = await fetch_connection_row(ctx.database_url, item["id"])
    response = await ctx.call(
        "PATCH",
        f"{CONNECTIONS}/{item['id']}",
        json={"name": name("renamed"), "status": "disabled"},
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["status"] == "disabled"
    assert data["credentials_set"] is True
    after = await fetch_connection_row(ctx.database_url, item["id"])
    assert after.encrypted_credentials == before.encrypted_credentials
    assert after.credential_hint == before.credential_hint
    assert data["updated_by"] == str(ctx.admin.id)


async def test_patch_with_secret_rotates_credentials(ctx: Ctx) -> None:
    item = await ctx.create_ok(http_body())
    before = await fetch_connection_row(ctx.database_url, item["id"])
    response = await ctx.call("PATCH", f"{CONNECTIONS}/{item['id']}", json={"secret": OTHER_SECRET})
    assert response.status_code == 200
    assert response.json()["data"]["credential_hint"] == "****" + OTHER_SECRET[-4:]
    after = await fetch_connection_row(ctx.database_url, item["id"])
    assert after.encrypted_credentials != before.encrypted_credentials
    assert OTHER_SECRET not in after.encrypted_credentials


async def test_patch_config_to_no_auth_clears_credentials(ctx: Ctx) -> None:
    item = await ctx.create_ok(http_body())
    response = await ctx.call(
        "PATCH",
        f"{CONNECTIONS}/{item['id']}",
        json={"config": {"base_url": "https://api.example.com/v1", "auth_mode": "none"}},
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["credentials_set"] is False
    assert data["credential_hint"] is None
    row = await fetch_connection_row(ctx.database_url, item["id"])
    assert row.encrypted_credentials is None


async def test_patch_config_to_required_without_secret_is_422(ctx: Ctx) -> None:
    item = await ctx.create_ok(
        http_body(config={"base_url": "https://a.example.com", "auth_mode": "none"}, secret=None)
    )
    response = await ctx.call(
        "PATCH",
        f"{CONNECTIONS}/{item['id']}",
        json={"config": {"base_url": "https://a.example.com", "auth_mode": "bearer"}},
    )
    assert response.status_code == 422
    assert ["body", "secret"] in [d["loc"] for d in response.json()["error"]["details"]]


async def test_patch_secret_when_forbidden_is_422(ctx: Ctx) -> None:
    item = await ctx.create_ok(
        http_body(config={"base_url": "https://a.example.com", "auth_mode": "none"}, secret=None)
    )
    response = await ctx.call("PATCH", f"{CONNECTIONS}/{item['id']}", json={"secret": OTHER_SECRET})
    assert response.status_code == 422


async def test_patch_type_is_rejected(ctx: Ctx) -> None:
    item = await ctx.create_ok(http_body())
    response = await ctx.call("PATCH", f"{CONNECTIONS}/{item['id']}", json={"type": "smtp"})
    assert response.status_code == 422


async def test_patch_empty_body_is_422_and_missing_is_404(ctx: Ctx) -> None:
    item = await ctx.create_ok(http_body())
    assert (await ctx.call("PATCH", f"{CONNECTIONS}/{item['id']}", json={})).status_code == 422
    missing = f"{CONNECTIONS}/{uuid.uuid4()}"
    assert (await ctx.call("PATCH", missing, json={"status": "disabled"})).status_code == 404
    assert (await ctx.call("GET", missing)).status_code == 404
    assert (await ctx.call("DELETE", missing)).status_code == 404


async def test_patch_duplicate_name_is_409(ctx: Ctx) -> None:
    first = await ctx.create_ok(http_body())
    second = await ctx.create_ok(http_body())
    response = await ctx.call(
        "PATCH", f"{CONNECTIONS}/{second['id']}", json={"name": first["name"].upper()}
    )
    assert response.status_code == 409


async def test_patch_replaces_allowed_projects(ctx: Ctx) -> None:
    first = await create_project_row(ctx.database_url, ctx.admin)
    second = await create_project_row(ctx.database_url, ctx.admin)
    item = await ctx.create_ok(http_body(allowed_project_ids=[str(first)]))
    response = await ctx.call(
        "PATCH", f"{CONNECTIONS}/{item['id']}", json={"allowed_project_ids": [str(second)]}
    )
    assert response.json()["data"]["allowed_project_ids"] == [str(second)]
    cleared = await ctx.call(
        "PATCH", f"{CONNECTIONS}/{item['id']}", json={"allowed_project_ids": []}
    )
    assert cleared.json()["data"]["allowed_project_ids"] == []


# ---- 篩選 ----


async def test_filters_by_type_status_and_project(ctx: Ctx) -> None:
    project = await create_project_row(ctx.database_url, ctx.admin)
    http = await ctx.create_ok(http_body(allowed_project_ids=[str(project)]))
    smtp = await ctx.create_ok(smtp_body(allowed_project_ids=[str(project)], status="disabled"))
    await ctx.create_ok(teams_body())

    by_project = await ctx.call("GET", CONNECTIONS, params={"project_id": str(project)})
    assert {c["id"] for c in by_project.json()["data"]} == {http["id"], smtp["id"]}
    assert by_project.json()["meta"]["total"] == 2

    by_type = await ctx.call(
        "GET", CONNECTIONS, params={"project_id": str(project), "type": "smtp"}
    )
    assert [c["id"] for c in by_type.json()["data"]] == [smtp["id"]]

    by_status = await ctx.call(
        "GET", CONNECTIONS, params={"project_id": str(project), "status": "active"}
    )
    assert [c["id"] for c in by_status.json()["data"]] == [http["id"]]

    invalid = await ctx.call("GET", CONNECTIONS, params={"type": "nope"})
    assert invalid.status_code == 422


# ---- 刪除 ----


async def test_delete_is_hard_delete_with_cascade(ctx: Ctx) -> None:
    project = await create_project_row(ctx.database_url, ctx.admin)
    item = await ctx.create_ok(http_body(allowed_project_ids=[str(project)]))
    response = await ctx.call("DELETE", f"{CONNECTIONS}/{item['id']}")
    assert response.status_code == 200
    assert response.json()["data"]["message"]
    assert (await ctx.call("GET", f"{CONNECTIONS}/{item['id']}")).status_code == 404
    assert await fetch_connection_row(ctx.database_url, item["id"]) is None
    assert await _link_count(ctx.database_url, item["id"]) == 0


async def test_deleting_project_cascades_links(ctx: Ctx) -> None:
    project = await create_project_row(ctx.database_url, ctx.admin)
    item = await ctx.create_ok(http_body(allowed_project_ids=[str(project)]))
    engine = create_async_engine(ctx.database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM projects WHERE id = :id"), {"id": project})
    finally:
        await engine.dispose()
    assert await _link_count(ctx.database_url, item["id"]) == 0
    fetched = await ctx.call("GET", f"{CONNECTIONS}/{item['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["data"]["allowed_project_ids"] == []


async def _link_count(database_url: str, connection_id: str) -> int:
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as conn:
            value = await conn.scalar(
                text("SELECT count(*) FROM external_connection_projects WHERE connection_id = :id"),
                {"id": uuid.UUID(connection_id)},
            )
    finally:
        await engine.dispose()
    return int(value or 0)


# ---- 稽核 ----


async def test_audit_records_have_no_secret(ctx: Ctx) -> None:
    project = await create_project_row(ctx.database_url, ctx.admin)
    item = await ctx.create_ok(http_body(allowed_project_ids=[str(project)]))
    await ctx.call("PATCH", f"{CONNECTIONS}/{item['id']}", json={"secret": OTHER_SECRET})
    await ctx.call("DELETE", f"{CONNECTIONS}/{item['id']}")

    rows = await fetch_audit(ctx.database_url, item["id"])
    assert [row.action for row in rows] == [
        "integration.connection_created",
        "integration.connection_updated",
        "integration.connection_deleted",
    ]
    for row in rows:
        dumped = json.dumps(row.details, ensure_ascii=False)
        assert SECRET not in dumped
        assert OTHER_SECRET not in dumped
        assert row.user_id == ctx.admin.id
        assert row.details["name"] == item["name"]
        assert row.details["type"] == "http"
        assert "credential_hint" in row.details
    created, updated, deleted = (row.details for row in rows)
    assert created["credential_rotated"] is True
    assert created["credential_hint"] == "****3Df2"
    assert created["allowed_project_ids"] == [str(project)]
    assert updated["changes"] == ["credentials"]
    assert updated["credential_rotated"] is True
    assert updated["credential_hint"] == "****" + OTHER_SECRET[-4:]
    assert deleted["allowed_project_ids"] == [str(project)]


async def test_whole_flow_logs_do_not_contain_secrets(
    ctx: Ctx, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()
    item = await ctx.create_ok(http_body())
    await ctx.call("PATCH", f"{CONNECTIONS}/{item['id']}", json={"secret": OTHER_SECRET})
    await ctx.create(http_body(config={"base_url": "ftp://x"}, secret=SECRET))
    await ctx.call("DELETE", f"{CONNECTIONS}/{item['id']}")
    output = capsys.readouterr()
    assert SECRET not in output.out + output.err
    assert OTHER_SECRET not in output.out + output.err


# ---- log_sanitizer（#61 新增的遮罩規則）----


def test_log_sanitizer_masks_connection_secret_keys_but_keeps_hint() -> None:
    cleaned = sanitize_value(
        {
            "credentials": {"secret": SECRET},
            "encrypted_credentials": "v1.abcd1234.xxxx",
            "smtp_password": SECRET,
            "webhook_url": "https://x.webhook.office.com/abc",
            "connection_string": "postgresql://u:p@h/d",
            "dsn": "postgresql://u:p@h/d",
            "internal_signature": "ab" * 32,
            "x-jb-internal-signature": "ab" * 32,
            "credential_hint": "****3Df2",
        },
        lambda value: value,
    )
    assert cleaned["credential_hint"] == "****3Df2"
    for key, value in cleaned.items():
        if key != "credential_hint":
            assert value == "[已遮蔽]", key


def test_log_sanitizer_masks_webhook_urls_and_url_passwords() -> None:
    teams = "https://contoso.webhook.office.com/webhookb2/aaa@bbb/IncomingWebhook/ccc/ddd"
    flow = (
        "https://prod-1.japaneast.logic.azure.com:443/workflows/abc/triggers/manual?sig=SeCrEt123"
    )
    power = (
        "https://default0123.49.environment.api.powerplatform.com:443/powerautomate/automations/"
        "direct/cu/31/workflows/abc/triggers/manual/paths/invoke?api-version=1&sig=PpSeCrEt456"
    )
    text_in = f"post {teams} then {flow} and {power} and postgresql://admin:hunter2pass@db.internal:5432/app"
    cleaned = scrub_secrets(text_in)
    for leaked in ("webhookb2", "SeCrEt123", "PpSeCrEt456", "hunter2pass"):
        assert leaked not in cleaned
    assert "postgresql://admin:[已遮蔽]@db.internal:5432/app" in cleaned
