"""外部連線設定：金鑰格式、各環境必填規則、未設定時的 API 行為。"""

from __future__ import annotations

import base64

import pytest
from pydantic import ValidationError

from app.core.config import ConfigurationError, Settings, load_settings
from app.core.permissions import IT_ADMIN
from tests.auth_helpers import access_token_of, bearer, login
from tests.conftest import (
    TEST_INTEGRATIONS_KEY,
    ClientFactory,
    build_settings,
    create_user,
)

DB = "postgresql+asyncpg://u:p@127.0.0.1:1/x"
REDIS = "redis://127.0.0.1:1/0"
BAD_KEY = "this-is-not-a-valid-key-value-xyz"


# main 在 production 另外要求的平台秘密（P4-a／P4-b、#82）；這裡給齊，只驗外部連線金鑰的規則
_PLATFORM_SECRETS = {
    "SECRETS_ENCRYPTION_KEY": "s" * 40,
    "SERVICE_SIGNING_SECRET": "v" * 40,
    "RUNTIME_INTERNAL_SECRET": "r" * 40,
}


def _env(monkeypatch: pytest.MonkeyPatch, **values: str) -> None:
    for name in (
        "INTEGRATIONS_ENCRYPTION_KEY",
        "INTEGRATIONS_ENCRYPTION_KEY_PREVIOUS",
        "INTERNAL_SERVICE_SECRET",
        "JWT_SECRET",
        "APP_ENV",
        *_PLATFORM_SECRETS,
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATABASE_URL", DB)
    monkeypatch.setenv("REDIS_URL", REDIS)
    for name, value in values.items():
        monkeypatch.setenv(name, value)


def test_invalid_key_format_fails_without_echoing_value(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(monkeypatch, INTEGRATIONS_ENCRYPTION_KEY=BAD_KEY)
    with pytest.raises(ConfigurationError) as info:
        load_settings()
    message = str(info.value)
    assert "INTEGRATIONS_ENCRYPTION_KEY" in message
    assert "base64" in message
    assert BAD_KEY not in message


def test_wrong_length_key_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    short = base64.b64encode(b"x" * 16).decode()
    _env(monkeypatch, INTEGRATIONS_ENCRYPTION_KEY=short)
    with pytest.raises(ConfigurationError) as info:
        load_settings()
    assert short not in str(info.value)


def test_invalid_previous_key_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(
        monkeypatch,
        INTEGRATIONS_ENCRYPTION_KEY=TEST_INTEGRATIONS_KEY,
        INTEGRATIONS_ENCRYPTION_KEY_PREVIOUS=f"{TEST_INTEGRATIONS_KEY},{BAD_KEY}",
    )
    with pytest.raises(ConfigurationError) as info:
        load_settings()
    assert BAD_KEY not in str(info.value)


def test_short_internal_secret_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(monkeypatch, INTERNAL_SERVICE_SECRET="too-short")
    with pytest.raises(ConfigurationError) as info:
        load_settings()
    assert "INTERNAL_SERVICE_SECRET" in str(info.value)
    assert "too-short" not in str(info.value)


def test_production_requires_encryption_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(monkeypatch, APP_ENV="production", JWT_SECRET="j" * 40, **_PLATFORM_SECRETS)
    with pytest.raises(ConfigurationError) as info:
        load_settings()
    assert "INTEGRATIONS_ENCRYPTION_KEY" in str(info.value)


def test_staging_requires_encryption_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(monkeypatch, APP_ENV="staging", JWT_SECRET="j" * 40)
    with pytest.raises(ConfigurationError):
        load_settings()


def test_production_with_key_is_valid(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(
        monkeypatch,
        APP_ENV="production",
        JWT_SECRET="j" * 40,
        INTEGRATIONS_ENCRYPTION_KEY=TEST_INTEGRATIONS_KEY,
        **_PLATFORM_SECRETS,
    )
    assert load_settings().encryption_key_bytes is not None


def test_empty_values_are_treated_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(monkeypatch, INTEGRATIONS_ENCRYPTION_KEY="", INTEGRATIONS_ENCRYPTION_KEY_PREVIOUS="")
    settings = load_settings()
    assert settings.encryption_key_bytes is None
    assert settings.previous_key_bytes == ()


def test_properties_decode_keys_and_hosts() -> None:
    settings = build_settings(
        integrations_encryption_key_previous=f"{TEST_INTEGRATIONS_KEY}, {TEST_INTEGRATIONS_KEY}",
        integrations_blocked_hosts=" LocalHost , Redis ,",
    )
    assert settings.encryption_key_bytes == b"0123456789abcdef0123456789abcdef"
    assert len(settings.previous_key_bytes) == 2
    assert settings.blocked_host_set == frozenset({"localhost", "redis"})


def test_settings_model_rejects_bad_key_directly() -> None:
    with pytest.raises(ValidationError):
        Settings.model_validate(
            {"database_url": DB, "redis_url": REDIS, "integrations_encryption_key": BAD_KEY}
        )


@pytest.mark.integration
async def test_unconfigured_development_app_warns_and_returns_503(
    make_auth_client: ClientFactory, migrated_database: str, capsys: pytest.CaptureFixture[str]
) -> None:
    account = await create_user(migrated_database, roles=(IT_ADMIN,))
    async with make_auth_client(app_env="development", integrations_encryption_key=None) as client:
        response = await login(client, account)
        headers = bearer(access_token_of(response))
        listing = await client.get("/api/v1/integrations/connections", headers=headers)
        anonymous = await client.get("/api/v1/integrations/connections")
    assert listing.status_code == 503
    assert listing.json()["error"]["code"] == "INTEGRATIONS_NOT_CONFIGURED"
    assert "INTEGRATIONS_ENCRYPTION_KEY" in listing.json()["error"]["message"]
    assert anonymous.status_code == 401
    # configure_logging 會換掉 root handler（caplog 收不到），日誌是寫到 stdout
    assert "integrations_not_configured" in capsys.readouterr().out
