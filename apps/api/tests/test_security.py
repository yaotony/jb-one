"""密碼雜湊、JWT、稽核內容過濾、JWT_SECRET 設定（不需要外部服務）。"""

from __future__ import annotations

import time
import uuid

import jwt
import pytest
from pydantic import ValidationError

from app.core.security import (
    InvalidAccessTokenError,
    create_access_token,
    decode_access_token,
    generate_refresh_token,
    hash_password,
    hash_refresh_token,
    verify_password,
)
from app.services.audit import sanitize_details
from tests.conftest import build_settings


def test_password_hash_is_argon2id_and_verifies() -> None:
    hashed = hash_password("a-very-secret-pass")
    assert hashed.startswith("$argon2id$")
    assert "a-very-secret-pass" not in hashed
    assert verify_password(hashed, "a-very-secret-pass")
    assert not verify_password(hashed, "wrong")
    assert not verify_password("not-a-hash", "anything")


def test_access_token_roundtrip_and_claims() -> None:
    settings = build_settings()
    user_id = uuid.uuid4()
    issued = create_access_token(settings, user_id=user_id, roles=["auditor"])
    claims = decode_access_token(settings, issued.token)
    assert claims.user_id == user_id
    assert claims.roles == ("auditor",)
    payload = jwt.decode(issued.token, options={"verify_signature": False})
    assert payload["exp"] - payload["iat"] == settings.access_token_ttl_seconds


def test_access_token_signed_with_other_secret_is_rejected() -> None:
    issued = create_access_token(
        build_settings(jwt_secret="x" * 40), user_id=uuid.uuid4(), roles=[]
    )
    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(build_settings(jwt_secret="y" * 40), issued.token)


def test_expired_access_token_is_rejected() -> None:
    settings = build_settings(access_token_ttl_seconds=1)
    issued = create_access_token(settings, user_id=uuid.uuid4(), roles=[])
    time.sleep(2.1)
    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(settings, issued.token)


def test_token_with_none_algorithm_is_rejected() -> None:
    settings = build_settings()
    forged = jwt.encode(
        {
            "sub": str(uuid.uuid4()),
            "type": "access",
            "iss": settings.jwt_issuer,
            "exp": 9e9,
            "iat": 0,
        },
        key="",
        algorithm="none",
    )
    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(settings, forged)


def test_refresh_tokens_are_random_and_hashed() -> None:
    first, second = generate_refresh_token(), generate_refresh_token()
    assert first != second
    assert len(first) >= 64
    assert hash_refresh_token(first) != first
    assert len(hash_refresh_token(first)) == 64


def test_sanitize_details_removes_sensitive_keys() -> None:
    cleaned = sanitize_details(
        {
            "reason": "invalid_password",
            "password": "p@ss",
            "nested": {"refresh_token": "abc", "Authorization": "Bearer x", "ok": 1},
            "items": [{"client_secret": "s"}],
        }
    )
    assert cleaned["reason"] == "invalid_password"
    assert cleaned["password"] != "p@ss"
    assert cleaned["nested"]["ok"] == 1
    for value in ("p@ss", "abc", "Bearer x", "'s'"):
        assert value not in str(cleaned)


def test_jwt_secret_required_in_production() -> None:
    with pytest.raises(ValidationError, match="JWT_SECRET"):
        build_settings(app_env="production")
    settings = build_settings(
        app_env="production",
        jwt_secret="z" * 32,
        secrets_encryption_key="k" * 32,
        service_signing_secret="s" * 32,
        runtime_internal_secret="r" * 32,
    )
    assert settings.jwt_secret_value == "z" * 32


def test_runtime_internal_secret_required_in_production() -> None:
    base = {
        "jwt_secret": "z" * 32,
        "secrets_encryption_key": "k" * 32,
        "service_signing_secret": "s" * 32,
    }
    for env in ("staging", "production"):
        with pytest.raises(ValidationError, match="RUNTIME_INTERNAL_SECRET"):
            build_settings(app_env=env, **base)
        with pytest.raises(ValidationError, match="RUNTIME_INTERNAL_SECRET"):
            build_settings(app_env=env, runtime_internal_secret="  ", **base)
    with pytest.raises(ValidationError):
        build_settings(runtime_internal_secret="short")


def test_runtime_internal_secret_is_optional_outside_production() -> None:
    assert build_settings().runtime_internal_secret_value is None
    assert build_settings(runtime_internal_secret="").runtime_internal_secret_value is None
    assert (
        build_settings(runtime_internal_secret="r" * 32).runtime_internal_secret_value == "r" * 32
    )


def test_secrets_encryption_key_required_in_production() -> None:
    with pytest.raises(ValidationError, match="SECRETS_ENCRYPTION_KEY"):
        build_settings(app_env="production", jwt_secret="z" * 32)
    with pytest.raises(ValidationError):
        build_settings(secrets_encryption_key="short")


def test_service_signing_secret_required_in_production() -> None:
    with pytest.raises(ValidationError, match="SERVICE_SIGNING_SECRET"):
        build_settings(app_env="production", jwt_secret="z" * 32, secrets_encryption_key="k" * 32)
    with pytest.raises(ValidationError, match="SERVICE_SIGNING_SECRET"):
        build_settings(
            app_env="staging",
            jwt_secret="z" * 32,
            secrets_encryption_key="k" * 32,
            service_signing_secret="  ",
        )
    with pytest.raises(ValidationError):
        build_settings(service_signing_secret="short")


def test_service_signing_secret_is_generated_outside_production() -> None:
    first = build_settings()
    second = build_settings()

    assert len(first.service_signing_secret_value) >= 32
    assert first.service_signing_secret_value != second.service_signing_secret_value
    assert build_settings(service_signing_secret="s" * 32).service_signing_secret_value == "s" * 32
    assert build_settings(service_signing_secret="").service_signing_secret_value


def test_jwt_secret_too_short_is_rejected() -> None:
    with pytest.raises(ValidationError):
        build_settings(jwt_secret="short")


def test_development_generates_random_secret_when_missing() -> None:
    first = build_settings(app_env="development")
    second = build_settings(app_env="development")
    assert len(first.jwt_secret_value) >= 32
    assert first.jwt_secret_value != second.jwt_secret_value
