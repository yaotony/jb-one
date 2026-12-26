"""runtime 驗證 api 簽發的 access token（#82）。

簽發一律用 api 的 `app.core.security.create_access_token`（只有測試可以 import `app`），
runtime 只用自己的 `decode_access_token` 驗證，確認兩邊的規則一致。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from app.core.config import Settings
from app.core.security import create_access_token

from jb_one_runtime.security import InvalidAccessTokenError, decode_access_token

SECRET = "runtime-security-test-secret-0123456789"
USER_ID = uuid.UUID("33333333-3333-3333-3333-333333333333")


def api_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "database_url": "postgresql+asyncpg://u:p@127.0.0.1:1/x",
        "redis_url": "redis://127.0.0.1:1/0",
        "app_env": "test",
        "jwt_secret": SECRET,
    }
    values.update(overrides)
    return Settings.model_validate(values)


def decode(token: str, *, secret: str = SECRET, issuer: str = "jb-one") -> uuid.UUID:
    return decode_access_token(token, secret=secret, algorithm="HS256", issuer=issuer)


def forge(**claims: object) -> str:
    now = datetime.now(UTC)
    payload: dict[str, object] = {
        "sub": str(USER_ID),
        "type": "access",
        "iss": "jb-one",
        "iat": now,
        "exp": now + timedelta(minutes=5),
    }
    payload.update(claims)
    payload = {key: value for key, value in payload.items() if value is not None}
    return jwt.encode(payload, SECRET, algorithm="HS256")


def test_token_signed_by_api_yields_the_user_id() -> None:
    token = create_access_token(api_settings(), user_id=USER_ID, roles=["general_user"])

    assert decode(token.token) == USER_ID


def test_expired_token_fails() -> None:
    token = create_access_token(api_settings(access_token_ttl_seconds=1), user_id=USER_ID, roles=[])
    expired = forge(exp=datetime.now(UTC) - timedelta(seconds=30))

    with pytest.raises(InvalidAccessTokenError):
        decode(expired)
    assert decode(token.token) == USER_ID  # 沒過期的同一組設定仍然可以


def test_wrong_signature_fails() -> None:
    token = create_access_token(api_settings(jwt_secret="x" * 40), user_id=USER_ID, roles=[])

    with pytest.raises(InvalidAccessTokenError):
        decode(token.token)


def test_wrong_type_fails() -> None:
    with pytest.raises(InvalidAccessTokenError):
        decode(forge(type="refresh"))
    with pytest.raises(InvalidAccessTokenError):
        decode(forge(type=None))


def test_wrong_issuer_fails() -> None:
    token = create_access_token(api_settings(jwt_issuer="someone-else"), user_id=USER_ID, roles=[])

    with pytest.raises(InvalidAccessTokenError):
        decode(token.token)
    assert decode(token.token, issuer="someone-else") == USER_ID


@pytest.mark.parametrize("missing", ["sub", "exp", "iat", "iss"])
def test_required_claims_are_enforced(missing: str) -> None:
    with pytest.raises(InvalidAccessTokenError):
        decode(forge(**{missing: None}))


def test_garbage_and_non_uuid_subject_fail() -> None:
    for bad in ("", "not-a-jwt", "a.b.c"):
        with pytest.raises(InvalidAccessTokenError):
            decode(bad)
    with pytest.raises(InvalidAccessTokenError):
        decode(forge(sub="not-a-uuid"))


def test_error_message_has_no_token_content() -> None:
    token = forge(type="refresh")
    with pytest.raises(InvalidAccessTokenError) as excinfo:
        decode(token)
    assert token not in str(excinfo.value)
