"""異常紀錄與告警的設定（環境變數，#48）。

api（webhook、系統監控彙總）與 worker（規則檔、偵測）共用。

預設值與 compose、`.env.example` 一致；格式錯誤時啟動失敗，錯誤訊息只列變數名稱（不含值）。
"""

from __future__ import annotations

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.backup_config import config_error

WEBHOOK_TOKEN_MIN_LENGTH = 16


class OpsConfig(BaseSettings):
    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    ops_alert_webhook_token: SecretStr | None = Field(
        default=None,
        description=(
            "Alertmanager 呼叫 POST /api/v1/ops/alerts/webhook 用的共享密鑰（Bearer）；"
            "未設定時 webhook 一律 401"
        ),
    )
    ops_prometheus_url: str = Field(
        default="http://prometheus:9090",
        description="Prometheus 位址（系統監控彙總的查詢、規則檔 reload）",
    )
    ops_alertmanager_url: str = Field(
        default="http://alertmanager:9093", description="Alertmanager 位址（系統監控彙總）"
    )
    ops_grafana_url: str | None = Field(
        default=None, description="Grafana 對外網址（系統監控頁的連結；未設定時不提供連結）"
    )
    ops_query_timeout_seconds: float = Field(
        default=3.0, gt=0, le=30, description="查詢 Prometheus／Alertmanager 的逾時秒數"
    )
    ops_rules_file: str = Field(
        default="/data/prometheus-rules/jb-one-alert-rules.yml",
        description="worker 產生的 Prometheus rules 檔路徑（與 Prometheus 共用的 volume）",
    )
    ops_monitor_interval_seconds: int = Field(
        default=60, ge=10, le=3600, description="worker 偵測內部事件（任務卡住、熔斷）的間隔秒數"
    )
    ops_rules_sync_interval_seconds: int = Field(
        default=300,
        ge=30,
        le=86400,
        description="worker 定期重新產生規則檔的間隔秒數（內容沒變就不 reload）",
    )

    @field_validator("ops_alert_webhook_token")
    @classmethod
    def _token_length(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not value.get_secret_value():
            return None
        if value is not None and len(value.get_secret_value()) < WEBHOOK_TOKEN_MIN_LENGTH:
            raise ValueError(f"長度至少 {WEBHOOK_TOKEN_MIN_LENGTH} 字元")
        return value

    @field_validator("ops_prometheus_url", "ops_alertmanager_url")
    @classmethod
    def _http_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if not value.startswith(("http://", "https://")):
            raise ValueError("必須以 http:// 或 https:// 開頭")
        return value

    @field_validator("ops_grafana_url")
    @classmethod
    def _optional_url(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        value = value.strip().rstrip("/")
        if not value.startswith(("http://", "https://")):
            raise ValueError("必須以 http:// 或 https:// 開頭")
        return value

    @property
    def webhook_token_value(self) -> str | None:
        token = self.ops_alert_webhook_token
        return None if token is None else token.get_secret_value()


def load_ops_config() -> OpsConfig:
    try:
        return OpsConfig()
    except ValidationError as exc:
        raise config_error("異常紀錄與告警設定格式錯誤：", exc) from None
