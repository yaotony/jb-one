"""Gitea 連線設定：一律由環境變數讀取。

管理 token 只在這裡讀，`repr`／序列化只會顯示 `**********`；不要放進 api 的 `Settings`。
"""

from __future__ import annotations

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_STATUS_CONTEXT = "jb-one/checks"


class GitConfigurationError(RuntimeError):
    """設定格式錯誤；訊息只列變數名稱，不含變數值。"""


class GiteaSettings(BaseSettings):
    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    gitea_url: str | None = Field(
        default=None,
        description="平台連 Gitea 的內部位址，例如 http://gitea:3000；未設定時不建立應用 repo",
    )
    gitea_admin_token: SecretStr | None = Field(
        default=None, description="Gitea 管理員的 access token（scope all），首次啟動後產生"
    )
    gitea_org: str = Field(
        default="jb-one-apps",
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$",
        description="應用 repo 所在的 organization",
    )
    gitea_timeout_seconds: float = Field(default=10.0, gt=0, le=120)
    gitea_provision_timeout_seconds: float = Field(
        default=30.0, gt=0, le=600, description="建立一個應用 repo（含保護與 token）的總時限"
    )
    gitea_required_status_context: str = Field(
        default=DEFAULT_STATUS_CONTEXT, min_length=1, max_length=255
    )
    gitea_agent_email_domain: str = Field(
        default="agents.jb-one.local", description="Agent 專屬帳號的 email 網域（不會真的寄信）"
    )

    @field_validator("gitea_url", "gitea_admin_token", mode="before")
    @classmethod
    def _empty_is_unset(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("gitea_url")
    @classmethod
    def _validate_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value.startswith(("http://", "https://")):
            raise ValueError("必須以 http:// 或 https:// 開頭")
        return value.rstrip("/")

    @property
    def configured(self) -> bool:
        return self.gitea_url is not None and self.gitea_admin_token is not None


def load_gitea_settings() -> GiteaSettings:
    try:
        return GiteaSettings()
    except ValidationError as exc:
        names = sorted({".".join(str(p) for p in item["loc"]).upper() for item in exc.errors()})
        raise GitConfigurationError("Gitea 設定格式錯誤：" + ", ".join(names)) from None
