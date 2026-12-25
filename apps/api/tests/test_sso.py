"""Entra ID SSO 綁定與登入（ADR-0013），以本機簽發 ID Token 的假 provider 測試。

對真實 PostgreSQL／Redis 執行，不連外部網路。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import pytest

from app.core.permissions import GENERAL_USER
from tests.auth_helpers import COOKIE, ME, REFRESH, access_token_of, bearer, refresh_tokens_of
from tests.conftest import ClientFactory, create_user
from tests.sso_helpers import (
    FRONTEND_URL,
    TENANT_ID,
    FakeProvider,
    audit_for_request,
    callback,
    error_code_of,
    failure_reasons,
    generate_rsa_key,
    install,
    load_user,
    new_oid,
    set_external_subject,
    sso_login,
    sso_overrides,
    start_sso,
)

pytestmark = pytest.mark.integration


def _success_location(next_path: str = "/") -> str:
    return f"{FRONTEND_URL}/login/callback?{urlencode({'next': next_path})}"


# ---- 綁定與登入 ----


async def test_first_login_binds_by_email_and_issues_refresh_cookie(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database, roles=(GENERAL_USER,), password=None)
    provider = FakeProvider()
    oid = new_oid()
    async with make_auth_client(configure=install(provider), **sso_overrides()) as client:
        response = await sso_login(client, provider, oid=oid, email=user.email.upper())

    assert response.status_code == 302
    assert response.headers["location"] == _success_location()
    assert "access_token" not in response.headers["location"]
    assert response.cookies.get(COOKIE)
    assert response.headers["cache-control"] == "no-store"

    stored = await load_user(migrated_database, user.id)
    assert stored.external_subject == f"{TENANT_ID}:{oid}"
    assert stored.last_login_at is not None

    rows = await audit_for_request(migrated_database, response)
    assert [row.action for row in rows] == ["auth.sso.bind", "auth.sso.login"]
    assert all(row.user_id == user.id for row in rows)
    assert rows[0].details["external_subject"] == f"{TENANT_ID}:{oid}"


async def test_second_login_matches_oid_even_if_email_changed(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database)
    provider = FakeProvider()
    oid = new_oid()
    async with make_auth_client(configure=install(provider), **sso_overrides()) as client:
        first = await sso_login(client, provider, oid=oid, email=user.email)
        client.cookies.clear()
        second = await sso_login(client, provider, oid=oid, email="renamed@another.example")

    assert first.headers["location"] == _success_location()
    assert second.headers["location"] == _success_location()
    rows = await audit_for_request(migrated_database, second)
    assert [row.action for row in rows] == ["auth.sso.login"]
    assert rows[0].user_id == user.id
    assert rows[0].details["first_bind"] is False
    stored = await load_user(migrated_database, user.id)
    assert stored.external_subject == f"{TENANT_ID}:{oid}"


async def test_sso_session_supports_refresh_and_me_like_password_login(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database, roles=(GENERAL_USER,))
    provider = FakeProvider()
    async with make_auth_client(configure=install(provider), **sso_overrides()) as client:
        await sso_login(client, provider, oid=new_oid(), email=user.email)
        refreshed = await client.post(REFRESH)
        assert refreshed.status_code == 200, refreshed.text
        access = access_token_of(refreshed)
        me = await client.get(ME, headers=bearer(access))
        again = await client.post(REFRESH)

    assert me.status_code == 200
    data = me.json()["data"]
    assert data["id"] == str(user.id)
    assert data["sso_bound"] is True
    assert GENERAL_USER in [role["code"] for role in data["roles"]]
    assert again.status_code == 200
    tokens = await refresh_tokens_of(migrated_database, user.id)
    assert len(tokens) == 3  # SSO 發 1 個，之後兩次 refresh 各輪替 1 個
    assert [token.revoked_at is None for token in tokens] == [False, False, True]


async def test_rebind_after_external_subject_cleared(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    """解綁（#6 的 API 會把 external_subject 清空）後，可用新的 oid 再次綁定。"""
    user = await create_user(migrated_database)
    await set_external_subject(migrated_database, user.id, f"{TENANT_ID}:{new_oid()}")
    await set_external_subject(migrated_database, user.id, None)
    provider = FakeProvider()
    oid = new_oid()
    async with make_auth_client(configure=install(provider), **sso_overrides()) as client:
        response = await sso_login(client, provider, oid=oid, email=user.email)

    assert response.headers["location"] == _success_location()
    stored = await load_user(migrated_database, user.id)
    assert stored.external_subject == f"{TENANT_ID}:{oid}"


async def test_next_path_is_kept_only_when_relative(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database)
    provider = FakeProvider()
    oid = new_oid()
    async with make_auth_client(configure=install(provider), **sso_overrides()) as client:
        ok = await sso_login(client, provider, oid=oid, email=user.email, next_path="/projects/1")
        evil = await sso_login(client, provider, oid=oid, next_path="//evil.example/x")

    assert ok.headers["location"] == _success_location("/projects/1")
    assert evil.headers["location"] == _success_location("/")


# ---- ADR-0013 的拒絕情境 ----


async def test_unknown_email_is_rejected_as_not_linked(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    provider = FakeProvider()
    async with make_auth_client(configure=install(provider), **sso_overrides()) as client:
        response = await sso_login(client, provider, oid=new_oid(), email="ghost@nowhere.example")

    assert error_code_of(response) == "SSO_NOT_LINKED"
    assert COOKIE not in response.headers.get("set-cookie", "")
    rows = await audit_for_request(migrated_database, response)
    assert failure_reasons(rows) == ["user_not_found"]
    assert rows[0].details["email"] == "ghost@nowhere.example"


async def test_missing_email_claim_is_rejected(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    provider = FakeProvider()
    async with make_auth_client(configure=install(provider), **sso_overrides()) as client:
        response = await sso_login(client, provider, oid=new_oid())

    assert error_code_of(response) == "SSO_NOT_LINKED"
    assert failure_reasons(await audit_for_request(migrated_database, response)) == [
        "email_missing"
    ]


async def test_inactive_account_is_rejected_on_first_bind(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database, status="disabled")
    provider = FakeProvider()
    async with make_auth_client(configure=install(provider), **sso_overrides()) as client:
        response = await sso_login(client, provider, oid=new_oid(), email=user.email)

    assert error_code_of(response) == "SSO_REJECTED"
    rows = await audit_for_request(migrated_database, response)
    assert failure_reasons(rows) == ["account_inactive"]
    assert rows[0].user_id == user.id
    assert (await load_user(migrated_database, user.id)).external_subject is None


async def test_inactive_account_is_rejected_when_already_bound(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database, status="disabled")
    oid = new_oid()
    await set_external_subject(migrated_database, user.id, f"{TENANT_ID}:{oid}")
    provider = FakeProvider()
    async with make_auth_client(configure=install(provider), **sso_overrides()) as client:
        response = await sso_login(client, provider, oid=oid, email=user.email)

    assert error_code_of(response) == "SSO_REJECTED"
    assert failure_reasons(await audit_for_request(migrated_database, response)) == [
        "account_inactive"
    ]


async def test_account_bound_to_another_oid_is_rejected(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database)
    original = f"{TENANT_ID}:{new_oid()}"
    await set_external_subject(migrated_database, user.id, original)
    provider = FakeProvider()
    async with make_auth_client(configure=install(provider), **sso_overrides()) as client:
        response = await sso_login(client, provider, oid=new_oid(), email=user.email)

    assert error_code_of(response) == "SSO_REJECTED"
    rows = await audit_for_request(migrated_database, response)
    assert failure_reasons(rows) == ["already_bound_to_other"]
    assert rows[0].user_id == user.id
    assert (await load_user(migrated_database, user.id)).external_subject == original


# ---- state／nonce／PKCE ----


async def test_wrong_state_is_rejected(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database)
    provider = FakeProvider()
    async with make_auth_client(configure=install(provider), **sso_overrides()) as client:
        location = await start_sso(client)
        code, _ = provider.authorize(location, oid=new_oid(), email=user.email)
        response = await callback(client, code=code, state="not-the-state")

    assert error_code_of(response) == "SSO_REJECTED"
    assert failure_reasons(await audit_for_request(migrated_database, response)) == [
        "state_invalid"
    ]
    assert provider.exchanged == 0


async def test_missing_state_is_rejected(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    provider = FakeProvider()
    async with make_auth_client(configure=install(provider), **sso_overrides()) as client:
        response = await callback(client, code="whatever", state=None)

    assert error_code_of(response) == "SSO_REJECTED"
    assert failure_reasons(await audit_for_request(migrated_database, response)) == [
        "state_missing"
    ]


async def test_state_is_single_use(make_auth_client: ClientFactory, migrated_database: str) -> None:
    user = await create_user(migrated_database)
    provider = FakeProvider()
    async with make_auth_client(configure=install(provider), **sso_overrides()) as client:
        location = await start_sso(client)
        code, state = provider.authorize(location, oid=new_oid(), email=user.email)
        binding = client.cookies.get("jb_one_sso_state")
        first = await callback(client, code=code, state=state)
        # 重放同一個 callback（連同原本的 state cookie）
        client.cookies.clear()
        assert binding
        client.cookies.set("jb_one_sso_state", binding)
        replay = await callback(client, code=code, state=state)

    assert first.headers["location"] == _success_location()
    assert error_code_of(replay) == "SSO_REJECTED"
    assert failure_reasons(await audit_for_request(migrated_database, replay)) == ["state_invalid"]
    assert len(await refresh_tokens_of(migrated_database, user.id)) == 1


async def test_state_from_another_browser_is_rejected(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    """攻擊者把自己的 callback 網址丟給受害者：受害者瀏覽器沒有對應的 state cookie。"""
    user = await create_user(migrated_database)
    provider = FakeProvider()
    async with make_auth_client(configure=install(provider), **sso_overrides()) as client:
        location = await start_sso(client)
        code, state = provider.authorize(location, oid=new_oid(), email=user.email)
        client.cookies.clear()
        response = await callback(client, code=code, state=state)

    assert error_code_of(response) == "SSO_REJECTED"
    assert failure_reasons(await audit_for_request(migrated_database, response)) == [
        "state_browser_mismatch"
    ]
    assert provider.exchanged == 0


async def test_wrong_nonce_is_rejected(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database)
    provider = FakeProvider()
    async with make_auth_client(configure=install(provider), **sso_overrides()) as client:
        response = await sso_login(
            client, provider, oid=new_oid(), email=user.email, nonce="another-nonce"
        )

    assert error_code_of(response) == "SSO_REJECTED"
    assert failure_reasons(await audit_for_request(migrated_database, response)) == [
        "nonce_mismatch"
    ]
    assert (await load_user(migrated_database, user.id)).external_subject is None


async def test_pkce_verifier_mismatch_is_rejected(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database)
    provider = FakeProvider()
    async with make_auth_client(configure=install(provider), **sso_overrides()) as client:
        response = await sso_login(
            client, provider, oid=new_oid(), email=user.email, code_challenge="tampered"
        )

    assert error_code_of(response) == "SSO_REJECTED"
    assert failure_reasons(await audit_for_request(migrated_database, response)) == [
        "pkce_mismatch"
    ]


async def test_provider_error_is_rejected(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    provider = FakeProvider()
    async with make_auth_client(configure=install(provider), **sso_overrides()) as client:
        location = await start_sso(client)
        _, state = provider.authorize(location)
        response = await callback(client, code=None, state=state, error="access_denied")

    assert error_code_of(response) == "SSO_REJECTED"
    rows = await audit_for_request(migrated_database, response)
    assert failure_reasons(rows) == ["provider_error"]
    assert rows[0].details["provider_error"] == "access_denied"


# ---- ID Token 驗證 ----


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"iss": "https://evil.example/v2.0"}, "invalid_issuer"),
        ({"aud": "someone-else"}, "invalid_audience"),
        (
            {
                "exp": datetime.now(UTC) - timedelta(minutes=10),
                "iat": datetime.now(UTC) - timedelta(hours=1),
                "nbf": datetime.now(UTC) - timedelta(hours=1),
            },
            "id_token_expired",
        ),
        ({"tid": "99999999-8888-7777-6666-555555555555"}, "tenant_mismatch"),
    ],
    ids=["issuer", "audience", "expired", "tenant"],
)
async def test_invalid_id_token_claims_are_rejected(
    make_auth_client: ClientFactory,
    migrated_database: str,
    overrides: dict[str, Any],
    reason: str,
) -> None:
    user = await create_user(migrated_database)
    provider = FakeProvider()
    async with make_auth_client(configure=install(provider), **sso_overrides()) as client:
        response = await sso_login(client, provider, oid=new_oid(), email=user.email, **overrides)

    assert error_code_of(response) == "SSO_REJECTED"
    assert failure_reasons(await audit_for_request(migrated_database, response)) == [reason]
    assert (await load_user(migrated_database, user.id)).external_subject is None


async def test_id_token_signed_with_unknown_key_is_rejected(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database)
    provider = FakeProvider()
    async with make_auth_client(configure=install(provider), **sso_overrides()) as client:
        response = await sso_login(
            client, provider, oid=new_oid(), email=user.email, signing_key=generate_rsa_key()
        )

    assert error_code_of(response) == "SSO_REJECTED"
    assert failure_reasons(await audit_for_request(migrated_database, response)) == [
        "invalid_signature"
    ]


# ---- rate limit 與停用 ----


async def test_sso_is_rate_limited_per_ip(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    provider = FakeProvider()
    async with make_auth_client(
        configure=install(provider), **sso_overrides(sso_rate_limit_ip_max=2)
    ) as client:
        await start_sso(client)
        await start_sso(client)
        response = await callback(client, code="x", state="y")

    assert error_code_of(response) == "RATE_LIMITED"
    rows = await audit_for_request(migrated_database, response)
    assert [row.action for row in rows] == ["auth.sso.rate_limited"]


async def test_disabled_sso_returns_404(make_auth_client: ClientFactory) -> None:
    async with make_auth_client(configure=install(FakeProvider())) as client:
        login = await client.get("/api/v1/auth/sso/login")
        cb = await client.get("/api/v1/auth/sso/callback", params={"code": "x", "state": "y"})

    for response in (login, cb):
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "SSO_DISABLED"
