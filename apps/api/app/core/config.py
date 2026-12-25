"""集中管理的應用設定：一律由環境變數讀取，啟動時驗證必填值。"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

AppEnv = Literal["development", "test", "staging", "production"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


class ConfigurationError(RuntimeError):
    """設定不完整或格式錯誤；訊息會列出有問題的環境變數名稱，不含變數值。"""


class DatabaseSettings(BaseSettings):
    """只含資料庫連線的設定，供 Alembic 與 seed 使用（不需要 Redis）。"""

    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    database_url: str = Field(
        description="PostgreSQL 連線字串，必須使用 asyncpg driver：postgresql+asyncpg://..."
    )

    @field_validator("database_url")
    @classmethod
    def _require_asyncpg(cls, value: str) -> str:
        if not value.startswith("postgresql+asyncpg://"):
            raise ValueError("必須以 postgresql+asyncpg:// 開頭")
        return value


class Settings(DatabaseSettings):
    """後端 API 的完整設定。"""

    redis_url: str = Field(description="Redis 連線字串：redis://host:port/db")
    app_env: AppEnv = "development"
    app_version: str = "0.1.0"
    log_level: LogLevel = "INFO"
    health_check_timeout_seconds: float = Field(default=2.0, gt=0, le=30)

    @field_validator("redis_url")
    @classmethod
    def _require_redis_scheme(cls, value: str) -> str:
        if not value.startswith(("redis://", "rediss://")):
            raise ValueError("必須以 redis:// 或 rediss:// 開頭")
        return value


def _describe(error: ValidationError) -> str:
    missing: list[str] = []
    invalid: list[str] = []
    for item in error.errors():
        name = ".".join(str(part) for part in item["loc"]).upper()
        if item["type"] == "missing":
            missing.append(name)
        else:
            invalid.append(f"{name}（{item['msg']}）")
    parts: list[str] = []
    if missing:
        parts.append("缺少必要環境變數：" + ", ".join(missing))
    if invalid:
        parts.append("環境變數格式錯誤：" + "; ".join(invalid))
    return "；".join(parts) or str(error)


def load_settings() -> Settings:
    """讀取並驗證設定；失敗時丟出 ConfigurationError 並指出是哪個變數。"""
    try:
        return Settings()
    except ValidationError as exc:
        raise ConfigurationError(_describe(exc)) from None


def load_database_settings() -> DatabaseSettings:
    try:
        return DatabaseSettings()
    except ValidationError as exc:
        raise ConfigurationError(_describe(exc)) from None
