"""帳密登入、refresh 輪替、登出、/auth/me、修改密碼、rate limiting。

對真實 PostgreSQL／Redis 執行。
"""

from __future__ import annotations

import asyncio

import pytest

from app.core.permissions import AUDITOR, GENERAL_USER, READ_PERMISSIONS, SYSTEM_ADMIN
from tests.auth_helpers import (
    CHANGE_PASSWORD,
    COOKIE,
    LOGOUT,
    ME,
    REFRESH,
    access_token_of,
    audit_rows,
    audit_rows_by_identifier,
    bearer,
    login,
    post_with_cookie,
    refresh_token_of,
    refresh_tokens_of,
)
from tests.conftest import ClientFactory, create_user

pytestmark = pytest.mark.integration


# ---- 登入 ----


async def test_login_with_employee_no_returns_access_token_and_refresh_cookie(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database, roles=(GENERAL_USER,))
    async with make_auth_client() as client:
        response = await login(client, user)

    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["data"]["token_type"] == "bearer"
    assert body["data"]["expires_in"] == 900
    assert body["data"]["access_token"]
    assert COOKIE not in response.text  # refresh token 不出現在 body
    set_cookie = response.headers["set-cookie"].lower()
    assert "httponly" in set_cookie
    assert "path=/api/v1/auth" in set_cookie
    assert "samesite=strict" in set_cookie
    assert response.headers["cache-control"] == "no-store"

    events = await audit_rows(migrated_database, user_id=user.id, action="auth.login.succeeded")
    assert len(events) == 1
    assert events[0].request_id == response.headers["X-Request-ID"]


async def test_login_with_email_is_case_insensitive(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database)
    async with make_auth_client() as client:
        response = await login(client, user, identifier=user.email.upper())

    assert response.status_code == 200


async def test_wrong_password_returns_401_and_is_audited(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database)
    wrong = "definitely-not-the-password"
    async with make_auth_client() as client:
        response = await login(client, user, password=wrong)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "INVALID_CREDENTIALS"
    assert COOKIE not in response.headers.get("set-cookie", "")

    events = await audit_rows(migrated_database, user_id=user.id, action="auth.login.failed")
    assert len(events) == 1
    assert events[0].details["reason"] == "invalid_password"
    assert wrong not in str(events[0].details)


async def test_unknown_account_returns_same_401_and_is_audited(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    identifier = "nobody-here@example.com"
    async with make_auth_client() as client:
        client.cookies.clear()
        response = await client.post(
            "/api/v1/auth/login", json={"identifier": identifier, "password": "whatever-123456"}
        )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "INVALID_CREDENTIALS"
    rows = await audit_rows_by_identifier(migrated_database, identifier)
    assert any(row["details"]["reason"] == "user_not_found" for row in rows)


async def test_password_login_disabled_account_is_rejected(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database, password_login_enabled=False)
    async with make_auth_client() as client:
        response = await login(client, user)

    assert response.status_code == 401
    events = await audit_rows(migrated_database, user_id=user.id, action="auth.login.failed")
    assert [event.details["reason"] for event in events] == ["password_login_disabled"]


async def test_inactive_account_is_rejected(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database, status="disabled")
    async with make_auth_client() as client:
        response = await login(client, user)

    assert response.status_code == 401
    events = await audit_rows(migrated_database, user_id=user.id, action="auth.login.failed")
    assert [event.details["reason"] for event in events] == ["account_inactive"]


async def test_sso_only_account_without_password_is_rejected(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database, password=None)
    async with make_auth_client() as client:
        response = await login(client, user, password="anything-at-all")

    assert response.status_code == 401


# ---- refresh 與輪替 ----


async def test_refresh_after_access_token_expired(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database, roles=(GENERAL_USER,))
    async with make_auth_client(access_token_ttl_seconds=1) as client:
        logged_in = await login(client, user)
        access = access_token_of(logged_in)
        assert (await client.get(ME, headers=bearer(access))).status_code == 200

        await asyncio.sleep(2.1)
        expired = await client.get(ME, headers=bearer(access))
        assert expired.status_code == 401
        assert expired.json()["error"]["code"] == "UNAUTHORIZED"

        refreshed = await post_with_cookie(client, REFRESH, refresh_token_of(logged_in))
        assert refreshed.status_code == 200
        new_access = access_token_of(refreshed)
        assert (await client.get(ME, headers=bearer(new_access))).status_code == 200


async def test_rotated_refresh_token_is_no_longer_valid(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database)
    async with make_auth_client() as client:
        first = refresh_token_of(await login(client, user))
        rotated = await post_with_cookie(client, REFRESH, first)
        assert rotated.status_code == 200
        second = refresh_token_of(rotated)
        assert second != first

        reused = await post_with_cookie(client, REFRESH, first)
        assert reused.status_code == 401

    rows = await refresh_tokens_of(migrated_database, user.id)
    old = next(row for row in rows if row.replaced_by is not None)
    assert old.revoked_at is not None


async def test_reusing_rotated_token_revokes_whole_chain(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database)
    async with make_auth_client() as client:
        first = refresh_token_of(await login(client, user))
        second = refresh_token_of(await post_with_cookie(client, REFRESH, first))
        third = refresh_token_of(await post_with_cookie(client, REFRESH, second))

        # 攻擊者拿到舊的 first 再用一次 → 整條鏈（含目前有效的 third）都撤銷
        assert (await post_with_cookie(client, REFRESH, first)).status_code == 401
        assert (await post_with_cookie(client, REFRESH, third)).status_code == 401

    rows = await refresh_tokens_of(migrated_database, user.id)
    assert len(rows) == 3
    assert all(row.revoked_at is not None for row in rows)
    events = await audit_rows(
        migrated_database, user_id=user.id, action="auth.refresh.reuse_detected"
    )
    assert len(events) == 1
    assert events[0].details["revoked_count"] == 1


async def test_reuse_does_not_touch_other_sessions(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database)
    async with make_auth_client() as client:
        other_device = refresh_token_of(await login(client, user))
        first = refresh_token_of(await login(client, user))
        await post_with_cookie(client, REFRESH, first)
        assert (await post_with_cookie(client, REFRESH, first)).status_code == 401

        assert (await post_with_cookie(client, REFRESH, other_device)).status_code == 200


async def test_refresh_without_cookie_returns_401(make_auth_client: ClientFactory) -> None:
    async with make_auth_client() as client:
        client.cookies.clear()
        response = await client.post(REFRESH)

    assert response.status_code == 401
    assert response.json()["success"] is False


async def test_refresh_after_logout_fails(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database)
    async with make_auth_client() as client:
        token = refresh_token_of(await login(client, user))
        logged_out = await post_with_cookie(client, LOGOUT, token)
        assert logged_out.status_code == 200
        cleared = logged_out.headers["set-cookie"].lower()
        assert f"{COOKIE}=" in cleared
        assert "max-age=0" in cleared

        assert (await post_with_cookie(client, REFRESH, token)).status_code == 401

    events = await audit_rows(migrated_database, user_id=user.id, action="auth.logout")
    assert len(events) == 1
    # 登出後重用不算輪替重用，不會觸發撤銷鏈的稽核
    assert not await audit_rows(
        migrated_database, user_id=user.id, action="auth.refresh.reuse_detected"
    )


async def test_logout_without_cookie_still_succeeds(make_auth_client: ClientFactory) -> None:
    async with make_auth_client() as client:
        client.cookies.clear()
        response = await client.post(LOGOUT)

    assert response.status_code == 200


# ---- /auth/me ----


async def test_me_returns_department_roles_and_permission_codes(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database, roles=(AUDITOR,))
    async with make_auth_client() as client:
        access = access_token_of(await login(client, user))
        response = await client.get(ME, headers=bearer(access))

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["id"] == str(user.id)
    assert data["employee_no"] == user.employee_no
    assert data["email"] == user.email
    assert data["department"]["code"] == "default"
    assert data["department"]["name"]
    assert data["roles"] == [{"code": "auditor", "name": "Auditor"}]
    assert data["permissions"] == sorted(READ_PERMISSIONS)
    assert data["password_login_enabled"] is True
    assert data["sso_bound"] is False
    assert "password_hash" not in response.text
    assert "$argon2" not in response.text


async def test_me_for_system_admin_includes_every_permission(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database, roles=(SYSTEM_ADMIN,))
    async with make_auth_client() as client:
        access = access_token_of(await login(client, user))
        data = (await client.get(ME, headers=bearer(access))).json()["data"]

    assert "users.manage" in data["permissions"]
    assert "audit_logs.read" in data["permissions"]


async def test_me_without_token_returns_401(make_auth_client: ClientFactory) -> None:
    async with make_auth_client() as client:
        response = await client.get(ME)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHORIZED"
    assert response.headers["www-authenticate"] == "Bearer"


async def test_me_with_tampered_token_returns_401(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database)
    async with make_auth_client() as client:
        access = access_token_of(await login(client, user))
        response = await client.get(ME, headers=bearer(access[:-2] + "xx"))

    assert response.status_code == 401


# ---- rate limiting ----


async def test_repeated_failed_logins_return_429(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database)
    async with make_auth_client(login_rate_limit_account_max=3) as client:
        statuses = [
            (await login(client, user, password="wrong-password-0000")).status_code
            for _ in range(3)
        ]
        blocked = await login(client, user)  # 正確密碼也擋

    assert statuses == [401, 401, 401]
    assert blocked.status_code == 429
    body = blocked.json()
    assert body["success"] is False
    assert body["error"]["code"] == "RATE_LIMITED"
    assert int(blocked.headers["retry-after"]) > 0
    rows = await audit_rows_by_identifier(migrated_database, user.employee_no)
    assert [row["action"] for row in rows].count("auth.login.rate_limited") == 1


async def test_successful_login_resets_failure_counter(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database)
    async with make_auth_client(login_rate_limit_account_max=3) as client:
        for _ in range(2):
            await login(client, user, password="wrong-password-0000")
        assert (await login(client, user)).status_code == 200
        for _ in range(2):
            await login(client, user, password="wrong-password-0000")
        assert (await login(client, user)).status_code == 200


async def test_login_rate_limit_per_ip(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database)
    async with make_auth_client(login_rate_limit_ip_max=2) as client:
        assert (await login(client, user)).status_code == 200
        assert (await login(client, user)).status_code == 200
        assert (await login(client, user)).status_code == 429


async def test_refresh_rate_limit_returns_429(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database)
    async with make_auth_client(refresh_rate_limit_ip_max=2) as client:
        token = refresh_token_of(await login(client, user))
        for _ in range(2):
            response = await post_with_cookie(client, REFRESH, token)
            assert response.status_code == 200
            token = refresh_token_of(response)
        blocked = await post_with_cookie(client, REFRESH, token)

    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "RATE_LIMITED"


# ---- 修改密碼 ----


async def test_change_password_requires_current_password(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database)
    new_password = "brand-new-password-42"
    async with make_auth_client() as client:
        access = access_token_of(await login(client, user))
        wrong = await client.post(
            CHANGE_PASSWORD,
            headers=bearer(access),
            json={"current_password": "not-my-password", "new_password": new_password},
        )
        assert wrong.status_code == 400
        assert wrong.json()["error"]["code"] == "INVALID_CURRENT_PASSWORD"

        unauthenticated = await client.post(
            CHANGE_PASSWORD,
            json={"current_password": user.password, "new_password": new_password},
        )
        assert unauthenticated.status_code == 401

    events = await audit_rows(
        migrated_database, user_id=user.id, action="auth.password.change_failed"
    )
    assert len(events) == 1


async def test_change_password_rejects_too_short_password(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database)
    async with make_auth_client() as client:
        access = access_token_of(await login(client, user))
        response = await client.post(
            CHANGE_PASSWORD,
            headers=bearer(access),
            json={"current_password": user.password, "new_password": "tiny-pw"},
        )

    assert response.status_code == 422
    assert "tiny-pw" not in response.text


async def test_change_password_success_revokes_other_sessions(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database)
    new_password = "brand-new-password-42"
    async with make_auth_client() as client:
        other_device = refresh_token_of(await login(client, user))
        this_login = await login(client, user)
        this_device = refresh_token_of(this_login)

        client.cookies.clear()
        response = await client.post(
            CHANGE_PASSWORD,
            headers={**bearer(access_token_of(this_login)), "Cookie": f"{COOKIE}={this_device}"},
            json={"current_password": user.password, "new_password": new_password},
        )
        assert response.status_code == 200

        assert (await post_with_cookie(client, REFRESH, other_device)).status_code == 401
        assert (await post_with_cookie(client, REFRESH, this_device)).status_code == 200
        assert (await login(client, user)).status_code == 401
        assert (await login(client, user, password=new_password)).status_code == 200

    events = await audit_rows(migrated_database, user_id=user.id, action="auth.password.changed")
    assert len(events) == 1
    assert events[0].details == {"revoked_sessions": 1}


# ---- 稽核內容不含敏感值 ----


async def test_audit_logs_never_contain_passwords_or_tokens(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    user = await create_user(migrated_database)
    new_password = "brand-new-password-42"
    async with make_auth_client() as client:
        await login(client, user, password="wrong-password-0000")
        logged_in = await login(client, user)
        refresh = refresh_token_of(logged_in)
        access = access_token_of(logged_in)
        rotated = await post_with_cookie(client, REFRESH, refresh)
        await post_with_cookie(client, REFRESH, refresh)  # 觸發重用偵測
        await client.post(
            CHANGE_PASSWORD,
            headers=bearer(access),
            json={"current_password": user.password, "new_password": new_password},
        )
        await post_with_cookie(client, LOGOUT, refresh_token_of(rotated))

    events = await audit_rows(migrated_database, user_id=user.id)
    actions = {event.action for event in events}
    assert {
        "auth.login.failed",
        "auth.login.succeeded",
        "auth.refresh.reuse_detected",
        "auth.password.changed",
        "auth.logout",
    } <= actions
    dumped = " ".join(str(event.details) for event in events)
    for secret in (user.password, new_password, "wrong-password-0000", refresh, access):
        assert secret not in dumped
