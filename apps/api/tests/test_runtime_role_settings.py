"""`load_runtime_role_settings`：runtime 資料庫角色密碼的格式與必填規則（單元測試，不需要服務）。"""

from __future__ import annotations

import pytest

from app.core.config import ConfigurationError, load_runtime_role_settings

_NAMES = ("APP_ENV", "RUNTIME_DB_PASSWORD", "RUNTIME_ADMIN_DB_PASSWORD")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _NAMES:
        monkeypatch.delenv(name, raising=False)


def test_development_without_passwords_is_allowed() -> None:
    settings = load_runtime_role_settings()
    assert settings.runtime_db_password is None
    assert settings.runtime_admin_db_password is None


def test_empty_string_is_treated_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RUNTIME_DB_PASSWORD", "")
    monkeypatch.setenv("RUNTIME_ADMIN_DB_PASSWORD", "")
    settings = load_runtime_role_settings()
    assert settings.runtime_db_password is None
    assert settings.runtime_admin_db_password is None


def test_valid_passwords_are_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RUNTIME_DB_PASSWORD", "abc_DEF-123")
    settings = load_runtime_role_settings()
    assert settings.runtime_db_password is not None
    assert settings.runtime_db_password.get_secret_value() == "abc_DEF-123"


@pytest.mark.parametrize(
    "bad", ["has'quote-1234", "has space 1234", "short", "中文密碼12345678", "a" * 129]
)
def test_invalid_password_format_is_rejected_without_leaking_value(
    monkeypatch: pytest.MonkeyPatch, bad: str
) -> None:
    monkeypatch.setenv("RUNTIME_DB_PASSWORD", bad)
    with pytest.raises(ConfigurationError) as excinfo:
        load_runtime_role_settings()
    assert "RUNTIME_DB_PASSWORD" in str(excinfo.value)
    assert bad not in str(excinfo.value)


@pytest.mark.parametrize("env", ["staging", "production"])
def test_missing_passwords_outside_development_are_rejected(
    monkeypatch: pytest.MonkeyPatch, env: str
) -> None:
    monkeypatch.setenv("APP_ENV", env)
    with pytest.raises(ConfigurationError, match="RUNTIME_DB_PASSWORD"):
        load_runtime_role_settings()
    monkeypatch.setenv("RUNTIME_DB_PASSWORD", "a" * 16)
    with pytest.raises(ConfigurationError, match="RUNTIME_ADMIN_DB_PASSWORD"):
        load_runtime_role_settings()


def test_production_requires_at_least_16_characters(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("RUNTIME_DB_PASSWORD", "a" * 15)
    monkeypatch.setenv("RUNTIME_ADMIN_DB_PASSWORD", "b" * 16)
    with pytest.raises(ConfigurationError, match="16"):
        load_runtime_role_settings()
    monkeypatch.setenv("RUNTIME_DB_PASSWORD", "a" * 16)
    settings = load_runtime_role_settings()
    assert settings.runtime_admin_db_password is not None
