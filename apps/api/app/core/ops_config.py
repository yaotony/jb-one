"""異常紀錄與告警的設定（環境變數，#48）。

api（webhook、系統監控彙總）與 worker（規則檔、偵測）共用。

預設值與 compose、`.env.example` 一致；格式錯誤時啟動失敗，錯誤訊息只列變數名稱（不含值）。
"""

from __future__ import annotations

import re

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.backup_config import config_error

WEBHOOK_TOKEN_MIN_LENGTH = 16
_SCHEDULE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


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

    api_call_retention_days: int = Field(
        default=90,
        ge=1,
        le=3650,
        description="應用 API 金鑰呼叫紀錄（app_api_calls）保留天數；ops-worker 每小時清除更舊的",
    )

    # ---- Maintenance Agent 與白名單修復（#57）----
    ops_loki_url: str = Field(
        default="http://loki:3100", description="Loki 位址（Maintenance Agent 的唯讀日誌查詢）"
    )
    ops_auto_remediation_enabled: bool = Field(
        default=True,
        description=(
            "自動修復總開關的預設值（ops_settings 沒有設定時）；false＝Agent 只診斷不動手。"
            "IT Admin 在維運設定頁改過就以資料庫為準"
        ),
    )
    ops_remediation_hourly_limit: int = Field(
        default=2,
        ge=1,
        le=20,
        description="同一目標一小時內最多修復幾次的預設值（ops_settings 沒有設定時）",
    )
    ops_auto_diagnose_window_seconds: int = Field(
        default=3600,
        ge=60,
        le=86400,
        description=(
            "medium 以上的異常建立後多久內會自動排診斷（worker 每次掃描時補排）；"
            "A12 停用期間建立、超過這段時間的異常不會在啟用後被補診斷"
        ),
    )
    ops_remediation_queues: str = Field(
        default="agents,ops",
        description="「清除過期佇列訊息」可以處理的 Celery 佇列（逗號分隔）",
    )
    ops_temp_attachment_max_age_hours: int = Field(
        default=24,
        ge=1,
        le=720,
        description="上傳後沒有送出的附件超過幾小時算過期暫存檔（「釋放附件暫存檔」動作）",
    )

    # ---- 正式發布的觀察期（P7-h #60）----
    prod_observation_minutes: int = Field(
        default=10,
        ge=0,
        le=1440,
        description=(
            "正式發布成功後的觀察期（分鐘）預設值；0＝不觀察。IT Admin 在維運設定頁改過就以資料庫"
            "（ops_settings.observation）為準"
        ),
    )
    prod_observation_failure_threshold: int = Field(
        default=3,
        ge=1,
        le=20,
        description="觀察期內健康檢查連續失敗幾次就自動回復（或開異常）的預設值；同上",
    )
    prod_observation_interval_seconds: int = Field(
        default=60,
        ge=10,
        le=3600,
        description=(
            "觀察期與應用健康檢查的間隔秒數（ops-worker 的 beat 排程，agents worker 執行）；"
            "改了要重啟 ops-worker"
        ),
    )

    # ---- 維運報告（#59）----
    ops_report_enabled: bool = Field(
        default=True, description="是否啟用每週一與每月 1 日的排程報告（手動產生不受影響）"
    )
    ops_report_schedule: str = Field(
        default="08:00",
        description="排程報告的產生時間 HH:MM（Celery 時區，即 BACKUP_TIMEZONE 的當地時間）",
    )
    ops_report_ai_summary_enabled: bool = Field(
        default=True,
        description=(
            "報告是否加上 AI「摘要與建議」段落的預設值（ops_settings 的 report_ai_summary_enabled "
            "有設定就以資料庫為準）；false＝完全不呼叫模型，報告其餘段落照常產生"
        ),
    )
    ops_report_pdf_font_path: str | None = Field(
        default=None,
        description=(
            "PDF 內嵌的 TrueType 字型檔路徑（含繁體中文）；未設定時用 PDF 內建的繁體中文字型"
            "（不內嵌，由閱讀器的系統字型顯示）"
        ),
    )

    @field_validator("ops_report_schedule")
    @classmethod
    def _check_report_schedule(cls, value: str) -> str:
        value = value.strip()
        if not _SCHEDULE.match(value):
            raise ValueError("格式必須是 HH:MM（24 小時制）")
        return value

    @field_validator("ops_report_pdf_font_path")
    @classmethod
    def _optional_path(cls, value: str | None) -> str | None:
        return None if value is None or not value.strip() else value.strip()

    @property
    def report_hour(self) -> int:
        return int(self.ops_report_schedule.split(":")[0])

    @property
    def report_minute(self) -> int:
        return int(self.ops_report_schedule.split(":")[1])

    @field_validator("ops_alert_webhook_token")
    @classmethod
    def _token_length(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not value.get_secret_value():
            return None
        if value is not None and len(value.get_secret_value()) < WEBHOOK_TOKEN_MIN_LENGTH:
            raise ValueError(f"長度至少 {WEBHOOK_TOKEN_MIN_LENGTH} 字元")
        return value

    @field_validator("ops_prometheus_url", "ops_alertmanager_url", "ops_loki_url")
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
    def remediation_queues(self) -> tuple[str, ...]:
        return tuple(q.strip() for q in self.ops_remediation_queues.split(",") if q.strip())

    @property
    def webhook_token_value(self) -> str | None:
        token = self.ops_alert_webhook_token
        return None if token is None else token.get_secret_value()


def load_ops_config() -> OpsConfig:
    try:
        return OpsConfig()
    except ValidationError as exc:
        raise config_error("異常紀錄與告警設定格式錯誤：", exc) from None
