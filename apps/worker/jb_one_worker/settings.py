"""worker 的設定（環境變數）。只放 worker 需要的；AI Gateway 的設定由 `jb_one_llm` 自己讀。"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator

from app.core.config import (
    AiContextSettings,
    AutomationSettings,
    ConfigurationError,
    DatabaseSettings,
    IntegrationsSettings,
    KnowledgeSettings,
    NotificationSettings,
    QaSettings,
)


class WorkerSettings(DatabaseSettings, AiContextSettings, KnowledgeSettings, QaSettings):
    redis_url: str = Field(description="Redis：Celery broker、result backend 與 SSE pub/sub")
    attachment_root: str = "/data/attachments"
    log_level: str = "INFO"
    ai_max_concurrent_tasks: int = Field(
        default=10, ge=1, description="同時執行的 AI 任務上限，超過的排隊（#29）"
    )
    task_redis_key_prefix: str = Field(
        default="jb-one:tasks", description="併發名額集合等任務狀態的 Redis key 前綴"
    )
    app_env: str = "development"
    ai_provider: Literal["anthropic", "demo"] = Field(
        default="anthropic",
        description="demo：不連模型，用 DemoProvider 固定回應（CI 的 E2E 與本機展示，P5-g #71）；"
        "staging／production 不允許",
    )

    # ---- 程式碼階段（#53）：A05／A06／A07 讀寫應用 repo、觸發建置 ----
    secrets_encryption_key: SecretStr | None = Field(
        default=None,
        description="解密應用 repo Agent token 的金鑰（與 api 同一把）；沒設定時程式碼階段失敗",
    )
    gitea_url: str | None = Field(
        default=None, description="Gitea 內部位址，例如 http://gitea:3000"
    )
    gitea_timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    code_generation_token_budget: int = Field(
        default=2_000_000,
        ge=1_000,
        le=50_000_000,
        description="一次生成（同一個父任務）所有程式碼階段合計的 Token 上限；用完任務 failed",
    )
    code_build_total_timeout_seconds: int = Field(
        default=3_600,
        ge=1,
        le=24 * 3600,
        description="一次生成所有建置（含自動修正後的重建）合計等待時間上限；超過任務 failed",
    )
    code_build_poll_seconds: float = Field(
        default=3.0, gt=0, le=60, description="等待 sandbox-worker 建置結果的輪詢間隔"
    )
    code_agent_max_turns: int = Field(
        default=25, ge=1, le=200, description="一次寫程式的工具迴圈最多幾輪模型呼叫"
    )

    # ---- 合併與部署（P4-f #54）：測試環境部署階段 ----
    gitea_admin_token: SecretStr | None = Field(
        default=None,
        description="平台的 Gitea 管理 token：只用來合併 PR（合併閘門通過後）；"
        "沒設定時部署階段失敗",
    )
    code_auto_merge_enabled: bool = Field(
        default=True,
        description="建置全部通過後自動合併、產生版本並部署到測試環境；"
        "false 時停在「建置通過、待合併」（緊急停用自動合併用）",
    )

    @field_validator("gitea_url", "secrets_encryption_key", "gitea_admin_token", mode="before")
    @classmethod
    def _empty_is_unset(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("redis_url")
    @classmethod
    def _require_redis_scheme(cls, value: str) -> str:
        if not value.startswith(("redis://", "rediss://")):
            raise ValueError("必須以 redis:// 或 rediss:// 開頭")
        return value

    @model_validator(mode="after")
    def _demo_only_outside_production(self) -> WorkerSettings:
        if self.ai_provider == "demo" and self.app_env in ("staging", "production"):
            raise ValueError("AI_PROVIDER=demo 不可用於 staging／production")
        return self


def load_worker_settings() -> WorkerSettings:
    try:
        return WorkerSettings()
    except ValidationError as exc:
        names = sorted({".".join(str(p) for p in e["loc"]).upper() for e in exc.errors()})
        raise ConfigurationError("worker 設定缺少或格式錯誤：" + ", ".join(names)) from None


class DispatcherSettings(
    DatabaseSettings, AutomationSettings, IntegrationsSettings, NotificationSettings
):
    """事件投遞程序（`jb_one_worker.dispatcher`，#69）：資料庫與 n8n 設定，不需要 Redis。

    投遞告警寄 Email／Teams（#63）時另外用到外部連線的加密金鑰（`INTEGRATIONS_ENCRYPTION_KEY`）、
    `AUTOMATION_ALERT_CONNECTION_ID` 與通知設定；沒設定告警連線就只寫稽核。
    """

    log_level: str = "INFO"
    frontend_url: str = Field(
        default="http://localhost:3000",
        description="告警信「開啟」連結的後備網址（WEB_BASE_URL 優先）",
    )
    dispatcher_heartbeat_path: str = Field(
        default="/tmp/jb-one-event-dispatcher.heartbeat",  # noqa: S108 - container 的 tmpfs
        description="每一輪更新的心跳檔（compose healthcheck 看它的修改時間）",
    )


def load_dispatcher_settings() -> DispatcherSettings:
    try:
        return DispatcherSettings()
    except ValidationError as exc:
        problems = sorted(
            {".".join(str(p) for p in e["loc"]).upper() or e["msg"] for e in exc.errors()}
        )
        raise ConfigurationError("投遞程序設定缺少或格式錯誤：" + ", ".join(problems)) from None
