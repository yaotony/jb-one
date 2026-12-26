"""runtime 設定（#82）：必填值、長度與錯誤訊息不含任何值。"""

from __future__ import annotations

import pytest

from jb_one_runtime.settings import ConfigurationError, load_runtime_settings

JWT = "j" * 40
INTERNAL = "i" * 40
DB_PASSWORD = "hunter2-database-password"


def env(monkeypatch: pytest.MonkeyPatch, **values: str | None) -> None:
    base: dict[str, str | None] = {
        "APP_ENV": "development",
        "RUNTIME_DATABASE_URL": f"postgresql+asyncpg://runtime:{DB_PASSWORD}@db:5432/x",
        "RUNTIME_ADMIN_DATABASE_URL": f"postgresql+asyncpg://runtime_admin:{DB_PASSWORD}@db:5432/x",
        "REDIS_URL": "redis://redis:6379/0",
        "JWT_SECRET": JWT,
        "RUNTIME_INTERNAL_SECRET": INTERNAL,
        "CORS_ORIGINS": None,
    }
    base.update(values)
    for name, value in base.items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)


def test_valid_settings_load_with_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    env(monkeypatch)

    settings = load_runtime_settings()

    assert settings.app_env == "development" and settings.jwt_algorithm == "HS256"
    assert settings.jwt_issuer == "jb-one"
    assert settings.runtime_database_pool_size == 10
    assert settings.runtime_database_max_overflow == 10
    assert settings.runtime_admin_pool_size == 2
    assert settings.runtime_app_cache_ttl_seconds == 300
    assert settings.runtime_deploy_statement_timeout_seconds == 60
    assert settings.cors_origin_list == ["http://localhost:3000", "http://127.0.0.1:3000"]
    assert settings.internal_secret_value == INTERNAL and settings.jwt_secret_value == JWT


@pytest.mark.parametrize("app_env", ["development", "test", "staging", "production"])
def test_jwt_secret_is_required_in_every_environment(
    monkeypatch: pytest.MonkeyPatch, app_env: str
) -> None:
    env(monkeypatch, APP_ENV=app_env, JWT_SECRET=None)

    with pytest.raises(ConfigurationError) as excinfo:
        load_runtime_settings()

    assert "JWT_SECRET" in str(excinfo.value)


@pytest.mark.parametrize("app_env", ["staging", "production"])
def test_internal_secret_is_required_in_staging_and_production(
    monkeypatch: pytest.MonkeyPatch, app_env: str
) -> None:
    env(monkeypatch, APP_ENV=app_env, RUNTIME_INTERNAL_SECRET=None)
    with pytest.raises(ConfigurationError, match="RUNTIME_INTERNAL_SECRET"):
        load_runtime_settings()

    env(monkeypatch, APP_ENV=app_env, RUNTIME_INTERNAL_SECRET="")  # 空字串視為未設定
    with pytest.raises(ConfigurationError, match="RUNTIME_INTERNAL_SECRET"):
        load_runtime_settings()


def test_internal_secret_is_optional_in_development(monkeypatch: pytest.MonkeyPatch) -> None:
    for value in (None, "", "   "):
        env(monkeypatch, RUNTIME_INTERNAL_SECRET=value)
        assert load_runtime_settings().internal_secret_value is None


def test_short_secrets_are_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    env(monkeypatch, JWT_SECRET="short")
    with pytest.raises(ConfigurationError, match="JWT_SECRET"):
        load_runtime_settings()

    env(monkeypatch, RUNTIME_INTERNAL_SECRET="short")
    with pytest.raises(ConfigurationError, match="RUNTIME_INTERNAL_SECRET"):
        load_runtime_settings()


def test_error_messages_never_contain_values(monkeypatch: pytest.MonkeyPatch) -> None:
    short = "tiny-secret-value"
    env(
        monkeypatch,
        APP_ENV="production",
        JWT_SECRET=short,
        RUNTIME_INTERNAL_SECRET=None,
        REDIS_URL="http://bad-scheme.example",
    )

    with pytest.raises(ConfigurationError) as excinfo:
        load_runtime_settings()

    message = str(excinfo.value)
    assert "JWT_SECRET" in message and "REDIS_URL" in message
    for leaked in (short, DB_PASSWORD, "bad-scheme.example"):
        assert leaked not in message
    assert excinfo.value.__cause__ is None  # 不附帶含輸入值的原始驗證錯誤


@pytest.mark.parametrize("name", ["RUNTIME_DATABASE_URL", "RUNTIME_ADMIN_DATABASE_URL"])
def test_database_urls_must_use_asyncpg(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    env(monkeypatch, **{name: f"postgresql://runtime:{DB_PASSWORD}@db/x"})

    with pytest.raises(ConfigurationError) as excinfo:
        load_runtime_settings()

    assert name in str(excinfo.value) and DB_PASSWORD not in str(excinfo.value)


def test_missing_required_variables_are_listed_by_name(monkeypatch: pytest.MonkeyPatch) -> None:
    env(monkeypatch, RUNTIME_DATABASE_URL=None, RUNTIME_ADMIN_DATABASE_URL=None, REDIS_URL=None)

    with pytest.raises(ConfigurationError) as excinfo:
        load_runtime_settings()

    message = str(excinfo.value)
    for name in ("RUNTIME_DATABASE_URL", "RUNTIME_ADMIN_DATABASE_URL", "REDIS_URL"):
        assert name in message


def test_cors_origins_are_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    for bad in ("*", "http://example.com/", "example.com"):
        env(monkeypatch, CORS_ORIGINS=bad)
        with pytest.raises(ConfigurationError, match="CORS_ORIGINS"):
            load_runtime_settings()
    env(monkeypatch, CORS_ORIGINS="https://a.example, https://b.example")
    assert load_runtime_settings().cors_origin_list == ["https://a.example", "https://b.example"]


def test_cache_ttl_range(monkeypatch: pytest.MonkeyPatch) -> None:
    for bad in ("0", "3601"):
        env(monkeypatch, RUNTIME_APP_CACHE_TTL_SECONDS=bad)
        with pytest.raises(ConfigurationError, match="RUNTIME_APP_CACHE_TTL_SECONDS"):
            load_runtime_settings()
    env(monkeypatch, RUNTIME_APP_CACHE_TTL_SECONDS="60")
    assert load_runtime_settings().runtime_app_cache_ttl_seconds == 60
