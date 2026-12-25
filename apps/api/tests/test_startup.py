"""啟動時的設定驗證。"""

import pytest
from pydantic import ValidationError

from app.main import create_app

VALID_ENV = {
    "APP_ENV": "production",
    "DATABASE_URL": "postgresql+asyncpg://app:real-password@db:5432/app",
    "REDIS_URL": "redis://:real-password@redis:6379/0",
}


def _set_env(monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> None:
    for name in VALID_ENV:
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)


def test_starts_with_valid_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch, VALID_ENV)

    assert create_app()


@pytest.mark.parametrize("missing", list(VALID_ENV))
def test_missing_variable_is_named_without_leaking_others(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    _set_env(monkeypatch, {k: v for k, v in VALID_ENV.items() if k != missing})

    with pytest.raises(ValidationError) as error:
        create_app()

    assert missing.lower() in str(error.value)
    assert "real-password" not in str(error.value)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("APP_ENV", "staging"),
        ("DATABASE_URL", "postgresql://app:real-password@db/app"),
        ("REDIS_URL", "http://redis"),
    ],
)
def test_invalid_value_stops_startup(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    _set_env(monkeypatch, VALID_ENV | {name: value})

    with pytest.raises(ValidationError) as error:
        create_app()

    assert name.lower() in str(error.value)
    assert "real-password" not in str(error.value)


def test_production_rejects_placeholder_password(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_env(monkeypatch, VALID_ENV | {"REDIS_URL": "redis://:change-me-redis@redis:6379/0"})

    with pytest.raises(ValidationError, match="REDIS_URL"):
        create_app()
