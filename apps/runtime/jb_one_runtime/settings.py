"""runtime 的設定：一律由環境變數讀取，啟動時驗證必填值。

- `JWT_SECRET` 一律必填（沒有隨機預設值）：runtime 只驗證 api 簽的 access token，
  金鑰必須與 api 相同，隨機產生一把永遠驗不過。
- `RUNTIME_INTERNAL_SECRET` 是內部介面（部署、重設測試資料）的共享密鑰：
  staging／production 必填；開發環境沒設定時內部介面一律 401。
- 設定錯誤的訊息只列環境變數名稱與規則，不含任何值。
"""

from __future__ import annotations

from typing import Literal, Self

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

AppEnv = Literal["development", "test", "staging", "production"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
JwtAlgorithm = Literal["HS256", "HS384", "HS512"]

_SECRET_REQUIRED_ENVS: frozenset[str] = frozenset({"staging", "production"})
SECRET_MIN_LENGTH = 32


class ConfigurationError(RuntimeError):
    """設定不完整或格式錯誤；訊息只列出有問題的環境變數名稱，不含變數值。"""


def _split_origins(value: str) -> list[str]:
    return [origin.strip() for origin in value.split(",") if origin.strip()]


class RuntimeSettings(BaseSettings):
    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    app_env: AppEnv = "development"
    app_version: str = "0.1.0"
    log_level: LogLevel = "INFO"
    health_check_timeout_seconds: float = Field(default=2.0, gt=0, le=30)

    # ---- 資料庫與 Redis ----
    runtime_database_url: str = Field(
        description="`runtime` 角色的連線字串：postgresql+asyncpg://runtime:...@host/db"
    )
    runtime_admin_database_url: str = Field(
        description="`runtime_admin` 角色的連線字串（只有部署用）"
    )
    redis_url: str = Field(description="Redis 連線字串：redis://host:port/db")
    runtime_database_pool_size: int = Field(default=10, ge=1, le=200)
    runtime_database_max_overflow: int = Field(default=10, ge=0, le=200)
    runtime_admin_pool_size: int = Field(default=2, ge=1, le=20)

    # ---- 登入 token（與 api 相同的金鑰、演算法與 issuer）----
    jwt_secret: SecretStr = Field(
        description="驗證 access token 的金鑰（與 api 相同），至少 32 字元"
    )
    jwt_algorithm: JwtAlgorithm = "HS256"
    jwt_issuer: str = "jb-one"

    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    # ---- 內部介面 ----
    runtime_internal_secret: SecretStr | None = Field(
        default=None,
        description=(
            "內部介面的共享密鑰（至少 32 字元）；staging／production 必填，未設定時內部介面一律 401"
        ),
    )

    # ---- 快取與部署 ----
    runtime_app_cache_ttl_seconds: int = Field(default=300, ge=1, le=3600)
    runtime_deploy_statement_timeout_seconds: int = Field(default=60, ge=1, le=3600)

    # ---- QA 執行環境（P5-b1 #75）----
    qa_keep_schema: bool = Field(
        default=False,
        description="true 時 teardown 不刪 QA schema 與角色（保留到下一次 prepare，方便除錯）",
    )
    qa_session_ttl_seconds: int = Field(
        default=7200,
        ge=60,
        le=86400,
        description="prepare 登記的身分夾具在 Redis 保留多久（秒）；過期後 execute 回 409",
    )

    # ---- 簽核逾期提醒（P6-a2 #68）----
    approval_overdue_hours: float = Field(
        default=24.0,
        ge=0,
        le=24 * 365,
        description=(
            "簽核的某一關等待超過幾小時發 `approval.overdue`（同一關只提醒一次）；0＝不提醒"
        ),
    )
    approval_overdue_scan_interval_seconds: float = Field(
        default=300.0, ge=10, le=86400, description="多久掃描一次逾期的簽核（秒）"
    )

    # ---- 報表（P6-e #66）----
    runtime_report_statement_timeout_ms: int = Field(
        default=10_000,
        ge=100,
        le=600_000,
        description="報表查詢的 `SET LOCAL statement_timeout`（毫秒）；超過回 504 `REPORT_TIMEOUT`",
    )
    runtime_report_max_rows: int = Field(
        default=10_000,
        ge=1,
        le=100_000,
        description="報表最多幾列（DSL 的 `max_rows` 不能超過它；超過的列不回傳）",
    )
    runtime_report_export_max_bytes: int = Field(
        default=10 * 1024 * 1024,
        ge=64 * 1024,
        le=100 * 1024 * 1024,
        description="匯出檔（xlsx／pdf）的大小上限（bytes）；超過回 413 `REPORT_TOO_LARGE`",
    )
    runtime_report_pdf_font_path: str | None = Field(
        default=None,
        description=(
            "PDF 要內嵌的中文字型（TrueType .ttf／.ttc）；沒設定時用 PDF 內建的繁體中文 CID 字型"
            " MSung-Light（不內嵌，由閱讀器的系統字型顯示）"
        ),
    )

    @field_validator("runtime_report_pdf_font_path", mode="before")
    @classmethod
    def _empty_font_is_unset(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("runtime_database_url", "runtime_admin_database_url")
    @classmethod
    def _require_asyncpg(cls, value: str) -> str:
        if not value.startswith("postgresql+asyncpg://"):
            raise ValueError("必須以 postgresql+asyncpg:// 開頭")
        return value

    @field_validator("redis_url")
    @classmethod
    def _require_redis_scheme(cls, value: str) -> str:
        if not value.startswith(("redis://", "rediss://")):
            raise ValueError("必須以 redis:// 或 rediss:// 開頭")
        return value

    @field_validator("cors_origins")
    @classmethod
    def _validate_cors_origins(cls, value: str) -> str:
        for origin in _split_origins(value):
            if origin == "*" or not origin.startswith(("http://", "https://")):
                raise ValueError("每個 origin 都要以 http:// 或 https:// 開頭，不可使用 *")
            if origin.endswith("/"):
                raise ValueError("origin 結尾不可有 /")
        return value

    @field_validator("runtime_internal_secret", mode="before")
    @classmethod
    def _empty_secret_is_unset(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("jwt_secret", "runtime_internal_secret")
    @classmethod
    def _secret_length(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value()) < SECRET_MIN_LENGTH:
            raise ValueError(f"長度至少 {SECRET_MIN_LENGTH} 字元")
        return value

    @model_validator(mode="after")
    def _require_internal_secret_in_deployed_envs(self) -> Self:
        if self.runtime_internal_secret is None and self.app_env in _SECRET_REQUIRED_ENVS:
            raise ValueError(f"RUNTIME_INTERNAL_SECRET 在 {self.app_env} 環境必填")
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        return _split_origins(self.cors_origins)

    @property
    def jwt_secret_value(self) -> str:
        return self.jwt_secret.get_secret_value()

    @property
    def internal_secret_value(self) -> str | None:
        if self.runtime_internal_secret is None:
            return None
        return self.runtime_internal_secret.get_secret_value()


def _describe(error: ValidationError) -> str:
    missing: list[str] = []
    invalid: list[str] = []
    for item in error.errors():
        name = ".".join(str(part) for part in item["loc"]).upper()
        if item["type"] == "missing":
            missing.append(name)
        else:
            # 不帶 input：訊息可能含密碼或金鑰
            invalid.append(f"{name}（{item['msg']}）" if name else str(item["msg"]))
    parts: list[str] = []
    if missing:
        parts.append("缺少必要環境變數：" + ", ".join(missing))
    if invalid:
        parts.append("環境變數格式錯誤：" + "; ".join(invalid))
    return "；".join(parts) or "設定錯誤"


def load_runtime_settings() -> RuntimeSettings:
    """讀取並驗證設定；失敗時丟出 ConfigurationError，只指出是哪個變數。"""
    try:
        return RuntimeSettings()
    except ValidationError as exc:
        raise ConfigurationError(_describe(exc)) from None
