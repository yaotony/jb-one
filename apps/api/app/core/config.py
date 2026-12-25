"""集中管理的設定，全部來自環境變數，啟動時驗證。"""

from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PLACEHOLDER_SECRET = "change-me"  # noqa: S105 - .env.example 的佔位值，不是密碼


class DatabaseSettings(BaseSettings):
    """migration 與 seed 只需要資料庫連線，不要求 Redis 等其他設定。"""

    # hide_input_in_errors：驗證失敗的訊息會進日誌，不可帶出連線字串
    model_config = SettingsConfigDict(extra="ignore", hide_input_in_errors=True)

    database_url: SecretStr

    @field_validator("database_url")
    @classmethod
    def _require_asyncpg(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith("postgresql+asyncpg://"):
            raise ValueError("必須以 postgresql+asyncpg:// 開頭")
        return value


class Settings(DatabaseSettings):
    app_env: Literal["development", "test", "production"]
    redis_url: SecretStr
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    readiness_timeout_seconds: float = 3.0

    @field_validator("redis_url")
    @classmethod
    def _require_redis_scheme(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith(("redis://", "rediss://")):
            raise ValueError("必須以 redis:// 或 rediss:// 開頭")
        return value

    @model_validator(mode="after")
    def _reject_placeholder_secrets_in_production(self) -> Self:
        if self.app_env != "production":
            return self
        for name, url in (("DATABASE_URL", self.database_url), ("REDIS_URL", self.redis_url)):
            if (urlsplit(url.get_secret_value()).password or "").startswith(PLACEHOLDER_SECRET):
                raise ValueError(f"{name} 仍在使用 .env.example 的佔位密碼")
        return self
