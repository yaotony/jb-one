"""集中管理的應用設定：一律由環境變數讀取，啟動時驗證必填值。"""

from __future__ import annotations

import base64
import binascii
import ipaddress
import re
import secrets
import uuid
from typing import Literal, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

AppEnv = Literal["development", "test", "staging", "production"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
JwtAlgorithm = Literal["HS256", "HS384", "HS512"]
SameSite = Literal["lax", "strict"]

# JWT_SECRET 一定要設定的環境；其他環境沒設定時每次啟動隨機產生（重啟後舊 token 失效）。
_SECRET_REQUIRED_ENVS: frozenset[str] = frozenset({"staging", "production"})
JWT_SECRET_MIN_LENGTH = 32


def _split_origins(value: str) -> list[str]:
    return [origin.strip() for origin in value.split(",") if origin.strip()]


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


class AiContextSettings(BaseSettings):
    """專案上下文組裝的上限（#28）；api（手動重新整理摘要）與 worker（Agent）共用。"""

    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    ai_context_max_messages: int = Field(
        default=30, ge=1, le=500, description="每次帶入本對話最近幾則使用者訊息"
    )
    ai_context_max_tokens: int = Field(
        default=60_000,
        ge=1_000,
        le=1_000_000,
        description="進模型前上下文的 token 估計上限；超過先截舊訊息，再要求重摘要",
    )
    ai_context_summary_max_tokens: int = Field(
        default=800, ge=100, le=8_000, description="AI 專案摘要的 token 上限"
    )


# 指標端點預設只接受 loopback 與私有網段（compose 內部網路的 Prometheus 在這些網段裡）。
DEFAULT_METRICS_ALLOWED_CIDRS = (
    "127.0.0.0/8,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,fc00::/7"
)
METRICS_TOKEN_MIN_LENGTH = 16

IpNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


def _parse_networks(value: str) -> list[IpNetwork]:
    return [
        ipaddress.ip_network(part.strip(), strict=False)
        for part in value.split(",")
        if part.strip()
    ]


class MetricsSettings(BaseSettings):
    """Prometheus 指標端點的存取控制（#45）；api 的 `/metrics` 與 worker 的指標 server 共用。

    兩個條件都要成立才回 200：來源 IP 在 `METRICS_ALLOWED_CIDRS` 內，而且帶
    `Authorization: Bearer <METRICS_TOKEN>`。沒設定 `METRICS_TOKEN` 時一律 403（等於關閉）。
    """

    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    metrics_token: SecretStr | None = Field(
        default=None,
        description="Prometheus 抓取指標用的 bearer token；未設定時指標端點一律 403",
    )
    metrics_allowed_cidrs: str = Field(
        default=DEFAULT_METRICS_ALLOWED_CIDRS,
        description="允許抓取指標的來源網段，逗號分隔（CIDR）",
    )

    @field_validator("metrics_token")
    @classmethod
    def _metrics_token_length(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not value.get_secret_value():
            return None
        if value is not None and len(value.get_secret_value()) < METRICS_TOKEN_MIN_LENGTH:
            raise ValueError(f"長度至少 {METRICS_TOKEN_MIN_LENGTH} 字元")
        return value

    @field_validator("metrics_allowed_cidrs")
    @classmethod
    def _validate_metrics_cidrs(cls, value: str) -> str:
        try:
            networks = _parse_networks(value)
        except ValueError:
            raise ValueError("每一段都要是 CIDR，例如 10.0.0.0/8") from None
        if not networks:
            raise ValueError("至少要有一個網段")
        return value

    @property
    def metrics_networks(self) -> list[IpNetwork]:
        return _parse_networks(self.metrics_allowed_cidrs)

    @property
    def metrics_token_value(self) -> str | None:
        return None if self.metrics_token is None else self.metrics_token.get_secret_value()


WEBHOOK_SECRET_MIN_LENGTH = 32
_WEBHOOK_SECRET_CHARS = re.compile(r"[A-Za-z0-9_-]+")


class AutomationSettings(BaseSettings):
    """事件 → n8n 管線（P6-a，#69）；api（反向代理）與投遞程序（worker）共用。

    `N8N_WEBHOOK_URL` 沒設定時投遞程序只記日誌、不投遞（事件留在 outbox）；
    有設定時 `N8N_WEBHOOK_SECRET` 必填（不送沒有簽章的事件）。
    """

    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    n8n_webhook_url: str | None = Field(
        default=None, description="平台事件 webhook（例：http://n8n:5678/webhook/jb-one-events）"
    )
    n8n_webhook_secret: SecretStr | None = Field(
        default=None, description="事件 HMAC-SHA256 簽章金鑰，n8n 驗章流程用同一個值"
    )
    n8n_internal_url: str = Field(
        default="http://n8n:5678", description="n8n 的內部位址（反向代理的目的地，不對外）"
    )
    n8n_api_key: SecretStr | None = Field(
        default=None,
        description="平台呼叫 n8n REST API 的 key（在 n8n 介面建立後填入；P6-b 推送流程時使用）",
    )
    automation_delivery_interval_seconds: float = Field(
        default=5.0, gt=0, le=300, description="沒有到期事件時，投遞程序多久再查一次"
    )
    automation_delivery_batch_size: int = Field(default=50, ge=1, le=1000)
    automation_delivery_timeout_seconds: float = Field(
        default=10.0, gt=0, le=120, description="每次 POST 到 n8n 的逾時秒數"
    )
    automation_retry_base_seconds: int = Field(
        default=10, ge=1, le=3600, description="退避基準：第 n 次失敗後等 base × 2^(n-1) 秒"
    )
    automation_retry_max_seconds: int = Field(
        default=300, ge=1, le=86_400, description="退避上限秒數"
    )
    automation_alert_failure_threshold: int = Field(
        default=5, ge=1, le=10_000, description="連續失敗幾次寫稽核 automation.delivery_failed"
    )
    automation_alert_after_seconds: int = Field(
        default=300,
        ge=1,
        le=86_400,
        description="或連續失敗持續幾秒（兩個條件先到先算）",
    )
    # ---- 自動化流程（P6-b，#62）----
    automation_schedule_interval_seconds: float = Field(
        default=30.0, gt=0, le=300, description="投遞程序多久檢查一次到期的平台排程"
    )
    automation_schedule_timezone: str = Field(
        default="Asia/Taipei", description="cron 以哪個時區解讀（IANA 名稱）"
    )
    n8n_api_timeout_seconds: float = Field(
        default=15.0, gt=0, le=120, description="平台呼叫 n8n REST API 的逾時秒數"
    )

    @field_validator("n8n_webhook_url", "n8n_webhook_secret", "n8n_api_key", mode="before")
    @classmethod
    def _empty_as_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("n8n_webhook_url", "n8n_internal_url")
    @classmethod
    def _http_url(cls, value: str | None) -> str | None:
        if value is not None and not value.startswith(("http://", "https://")):
            raise ValueError("必須以 http:// 或 https:// 開頭")
        return value

    @field_validator("n8n_webhook_secret")
    @classmethod
    def _webhook_secret_format(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return value
        secret = value.get_secret_value()
        if len(secret) < WEBHOOK_SECRET_MIN_LENGTH:
            raise ValueError(f"長度至少 {WEBHOOK_SECRET_MIN_LENGTH} 字元")
        # n8n-import 會把它套進驗章流程，只允許 token_urlsafe 的字元
        if not _WEBHOOK_SECRET_CHARS.fullmatch(secret):
            raise ValueError("只能用英數字與 - _")
        return value

    @field_validator("automation_schedule_timezone")
    @classmethod
    def _valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("不是有效的 IANA 時區名稱（例：Asia/Taipei）") from None
        return value

    @model_validator(mode="after")
    def _require_secret_with_url(self) -> Self:
        if self.n8n_webhook_url is not None and self.n8n_webhook_secret is None:
            raise ValueError("N8N_WEBHOOK_URL 有設定時 N8N_WEBHOOK_SECRET 必填")
        return self

    @property
    def delivery_enabled(self) -> bool:
        return self.n8n_webhook_url is not None and self.n8n_webhook_secret is not None

    @property
    def n8n_webhook_secret_value(self) -> str:
        assert self.n8n_webhook_secret is not None  # noqa: S101 - 呼叫端先檢查 delivery_enabled
        return self.n8n_webhook_secret.get_secret_value()

    @property
    def n8n_api_key_value(self) -> str | None:
        return None if self.n8n_api_key is None else self.n8n_api_key.get_secret_value()


INTEGRATIONS_KEY_BYTES = 32
INTERNAL_SECRET_MIN_LENGTH = 32
_KEY_FORMAT_MESSAGE = "必須是 base64 編碼的 32 bytes"


def decode_key_b64(value: str) -> bytes:
    """base64（標準或 urlsafe，可省略補齊）解碼並要求剛好 32 bytes；錯誤訊息不含值。"""
    text = value.strip()
    padded = text + "=" * (-len(text) % 4)
    decoded: bytes | None = None
    for decoder in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            decoded = decoder(padded)
        except (binascii.Error, ValueError):
            continue
        if len(decoded) == INTEGRATIONS_KEY_BYTES:
            return decoded
    raise ValueError(_KEY_FORMAT_MESSAGE)


class IntegrationsSettings(BaseSettings):
    """外部連線管理（P6-d，#61）：憑證加密金鑰、內部服務簽章與測試連線設定。

    `INTEGRATIONS_ENCRYPTION_KEY` 在 staging／production 必填（見 `Settings`）；
    development／test 沒設定時 integrations API 回 503。
    """

    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    integrations_encryption_key: SecretStr | None = Field(
        default=None, description="AES-256-GCM 金鑰（base64，解碼後 32 bytes）"
    )
    integrations_encryption_key_previous: SecretStr | None = Field(
        default=None, description="換金鑰期間的舊金鑰；逗號分隔可多把，只用來解密"
    )
    internal_service_secret: SecretStr | None = Field(
        default=None, description="內部服務（n8n 等）呼叫 resolve 端點的 HMAC 簽章金鑰"
    )
    internal_signature_max_skew_seconds: int = Field(default=300, ge=30, le=900)
    integrations_test_timeout_seconds: float = Field(default=5.0, gt=0, le=30)
    # 平台代 n8n 呼叫 HTTP 外部連線（#63，`POST /connections/{id}/invoke`）
    integrations_invoke_timeout_seconds: float = Field(default=15.0, gt=0, le=120)
    integrations_invoke_max_response_bytes: int = Field(
        default=256 * 1024, ge=1024, le=10 * 1024 * 1024
    )
    integrations_blocked_hosts: str = "localhost,postgres,redis,api,worker,web,n8n"
    integrations_redis_key_prefix: str = "jb-one:integrations"

    @field_validator(
        "integrations_encryption_key",
        "integrations_encryption_key_previous",
        "internal_service_secret",
        mode="before",
    )
    @classmethod
    def _integrations_empty_as_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("integrations_encryption_key")
    @classmethod
    def _key_format(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None:
            decode_key_b64(value.get_secret_value())
        return value

    @field_validator("integrations_encryption_key_previous")
    @classmethod
    def _previous_key_format(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None:
            for item in value.get_secret_value().split(","):
                if item.strip():
                    decode_key_b64(item)
        return value

    @field_validator("internal_service_secret")
    @classmethod
    def _internal_secret_length(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value()) < INTERNAL_SECRET_MIN_LENGTH:
            raise ValueError(f"長度至少 {INTERNAL_SECRET_MIN_LENGTH} 字元")
        return value

    @property
    def encryption_key_bytes(self) -> bytes | None:
        if self.integrations_encryption_key is None:
            return None
        return decode_key_b64(self.integrations_encryption_key.get_secret_value())

    @property
    def previous_key_bytes(self) -> tuple[bytes, ...]:
        if self.integrations_encryption_key_previous is None:
            return ()
        raw = self.integrations_encryption_key_previous.get_secret_value()
        return tuple(decode_key_b64(item) for item in raw.split(",") if item.strip())

    @property
    def internal_service_secret_value(self) -> str | None:
        if self.internal_service_secret is None:
            return None
        return self.internal_service_secret.get_secret_value()

    @property
    def blocked_host_set(self) -> frozenset[str]:
        return frozenset(
            item.strip().lower()
            for item in self.integrations_blocked_hosts.split(",")
            if item.strip()
        )


def load_integrations_settings() -> IntegrationsSettings:
    """只讀外部連線相關的環境變數（rekey 腳本用）；格式錯誤時訊息不含變數值。"""
    try:
        return IntegrationsSettings()
    except ValidationError as exc:
        raise ConfigurationError(_describe(exc)) from None


KNOWLEDGE_CLASSIFICATIONS = ("public", "internal", "confidential")


class KnowledgeSettings(BaseSettings):
    """知識庫（P6-f，#70）；api（上傳、檢索）與 worker（切段、embedding）共用。"""

    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    knowledge_root: str = Field(
        default="/data/knowledge",
        description="知識文件存放目錄（compose volume `knowledge`）；路徑用 uuid 分層，不用原檔名",
    )
    knowledge_max_bytes: int = Field(default=20 * 1024 * 1024, ge=1, le=200 * 1024 * 1024)
    knowledge_chunk_tokens: int = Field(
        default=500, ge=50, le=8000, description="每段的 token 估計上限"
    )
    knowledge_chunk_overlap: int = Field(
        default=50, ge=0, le=2000, description="相鄰段落重疊的 token 估計量（必須小於段長）"
    )
    knowledge_cloud_blocked_classifications: str = Field(
        default="",
        description="逗號分隔；這些分級不送雲端 embedding（例：confidential）",
    )
    knowledge_search_max_limit: int = Field(default=20, ge=1, le=100)
    knowledge_agent_min_score: float = Field(
        default=0.3,
        ge=0,
        le=1,
        description="Agent 檢索知識庫的最低相似度（cosine，1＝完全相同）；低於的段落不算命中。"
        "門檻與 embedding 模型有關，換模型後要重新校準（見 docs/AGENTS_CATALOG.md）",
    )

    @field_validator("knowledge_cloud_blocked_classifications")
    @classmethod
    def _known_classifications(cls, value: str) -> str:
        items = [item.strip().lower() for item in value.split(",") if item.strip()]
        unknown = sorted(set(items) - set(KNOWLEDGE_CLASSIFICATIONS))
        if unknown:
            raise ValueError("只能是 public、internal、confidential（逗號分隔）")
        return ",".join(items)

    @model_validator(mode="after")
    def _overlap_smaller_than_chunk(self) -> Self:
        if self.knowledge_chunk_overlap >= self.knowledge_chunk_tokens:
            raise ValueError("KNOWLEDGE_CHUNK_OVERLAP 必須小於 KNOWLEDGE_CHUNK_TOKENS")
        return self

    @property
    def cloud_blocked_classifications(self) -> frozenset[str]:
        return frozenset(
            item for item in self.knowledge_cloud_blocked_classifications.split(",") if item
        )

    def cloud_allowed(self, classification: str) -> bool:
        return classification not in self.cloud_blocked_classifications


_ALLOWLIST_ENTRY = re.compile(r"^(@[^@\s]+|[^@\s]+@[^@\s]+)$")


def _split_addresses(value: str) -> list[str]:
    return [item.strip().lower() for item in value.split(",") if item.strip()]


class NotificationSettings(BaseSettings):
    """通知（P6-c，#63）：測試環境改寄、告警連線、開啟連結；api 與投遞程序（告警）共用。

    - `NOTIFICATIONS_REDIRECT_TO`：逗號分隔的 email。有設定時，不在白名單的收件人
      一律改寄到這些信箱，
      內容頂部標示原收件人（測試環境用，避免打擾真實同事）。
    - `NOTIFICATIONS_ALLOWLIST`：逗號分隔的 email 或 `@網域`。只設白名單（沒設改寄）時，不在白名單的
      收件人不寄（記 skipped）。兩個都沒設＝正常寄送。
    - `AUTOMATION_ALERT_CONNECTION_ID`：事件投遞連續失敗告警要用的外部連線
      （smtp 或 teams_webhook）；
      沒設定只寫稽核。
    - `WEB_BASE_URL`：通知裡「開啟」連結的前端網址；沒設定用 `FRONTEND_URL`。
    """

    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    notifications_redirect_to: str = Field(default="", description="改寄的測試信箱（逗號分隔）")
    notifications_allowlist: str = Field(
        default="", description="白名單：email 或 @網域（逗號分隔）"
    )
    automation_alert_connection_id: uuid.UUID | None = Field(
        default=None, description="投遞告警用的 smtp／teams_webhook 連線 ID"
    )
    notifications_send_timeout_seconds: float = Field(default=15.0, gt=0, le=120)
    web_base_url: str | None = Field(default=None, description="通知開啟連結的前端網址")
    # ---- 排程寄送報表（P6-e #66）：匯出檔暫存在 Redis，送 Email 時以附件 ID 取用 ----
    report_attachment_ttl_seconds: int = Field(
        default=3600, ge=60, le=86400, description="報表附件在 Redis 保留幾秒（過期後不能再寄）"
    )
    report_attachment_max_bytes: int = Field(
        default=10 * 1024 * 1024,
        ge=64 * 1024,
        le=50 * 1024 * 1024,
        description="平台接受的報表附件大小上限（runtime 另有 RUNTIME_REPORT_EXPORT_MAX_BYTES）",
    )

    @field_validator("automation_alert_connection_id", "web_base_url", mode="before")
    @classmethod
    def _notifications_empty_as_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("notifications_redirect_to")
    @classmethod
    def _redirect_emails(cls, value: str) -> str:
        items = _split_addresses(value)
        if any(not re.fullmatch(r"[^@\s]+@[^@\s]+", item) for item in items):
            raise ValueError("必須是逗號分隔的 email")
        return ",".join(items)

    @field_validator("notifications_allowlist")
    @classmethod
    def _allowlist_entries(cls, value: str) -> str:
        items = _split_addresses(value)
        if any(not _ALLOWLIST_ENTRY.fullmatch(item) for item in items):
            raise ValueError("必須是逗號分隔的 email 或 @網域")
        return ",".join(items)

    @field_validator("web_base_url")
    @classmethod
    def _web_base_url(cls, value: str | None) -> str | None:
        if value is not None and not value.startswith(("http://", "https://")):
            raise ValueError("必須以 http:// 或 https:// 開頭")
        return None if value is None else value.rstrip("/")

    @property
    def redirect_addresses(self) -> list[str]:
        return _split_addresses(self.notifications_redirect_to)

    @property
    def allowlist_entries(self) -> frozenset[str]:
        return frozenset(_split_addresses(self.notifications_allowlist))

    @property
    def redirect_active(self) -> bool:
        return bool(self.notifications_redirect_to or self.notifications_allowlist)

    def link_base(self, fallback: str) -> str:
        return (self.web_base_url or fallback).rstrip("/")


class QaSettings(BaseSettings):
    """QA 執行（P5-b1 #75）：worker 執行、api 讀日誌。

    - `QA_CASE_TIMEOUT_SECONDS`：每個案例的時限（含它的所有 API 呼叫）。
    - `QA_RUN_TIMEOUT_SECONDS`：整次執行的時限（prepare、全部案例、teardown）；超過結果是 `error`。
    - `QA_MAX_CASES`：一次最多執行幾個案例；超過的標成 skipped。
    - `QA_LOG_ROOT`：完整日誌目錄（`<application_id>/<qa_run_id>.log`；worker 寫、api 唯讀）。
    """

    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    qa_case_timeout_seconds: float = Field(default=30.0, gt=0, le=600)
    qa_run_timeout_seconds: float = Field(default=900.0, gt=0, le=6 * 3600)
    qa_max_cases: int = Field(default=500, ge=1, le=5000)
    qa_log_root: str = Field(
        default="/data/qa-logs",
        description="QA 完整日誌目錄（compose volume `qa-logs`；worker 寫、api 唯讀）",
    )
    qa_log_tail_bytes: int = Field(
        default=512 * 1024, ge=1024, description="GET /qa/runs/{id}/logs 最多回傳的位元組（取結尾）"
    )


def load_qa_settings() -> QaSettings:
    try:
        return QaSettings()
    except ValidationError as exc:
        names = sorted({".".join(str(p) for p in e["loc"]).upper() for e in exc.errors()})
        raise ConfigurationError("QA 設定格式錯誤：" + ", ".join(names)) from None


class Settings(
    DatabaseSettings,
    AiContextSettings,
    MetricsSettings,
    AutomationSettings,
    IntegrationsSettings,
    KnowledgeSettings,
    NotificationSettings,
    QaSettings,
):
    """後端 API 的完整設定。"""

    redis_url: str = Field(description="Redis 連線字串：redis://host:port/db")
    app_env: AppEnv = "development"
    app_version: str = "0.1.0"
    log_level: LogLevel = "INFO"
    health_check_timeout_seconds: float = Field(default=2.0, gt=0, le=30)

    # ---- 資料庫連線池（每個 api 程序；預設即 SQLAlchemy 預設，壓力測試調校用，#50）----
    database_pool_size: int = Field(default=5, ge=1, le=200, description="常駐連線數")
    database_max_overflow: int = Field(default=10, ge=0, le=200, description="尖峰時額外連線數")

    # ---- CORS（前端與 API 不同 origin 時；逗號分隔，不可用 *）----
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    # ---- 登入與 Token ----
    jwt_secret: SecretStr | None = Field(
        default=None, description="簽發 access token 的金鑰；staging／production 必填"
    )
    jwt_algorithm: JwtAlgorithm = "HS256"
    jwt_issuer: str = "jb-one"
    access_token_ttl_seconds: int = Field(default=900, ge=1, le=3600)
    refresh_token_ttl_seconds: int = Field(default=14 * 24 * 3600, ge=60, le=90 * 24 * 3600)
    auth_cookie_name: str = "jb_one_refresh"
    auth_cookie_secure: bool = True
    auth_cookie_samesite: SameSite = "strict"
    auth_cookie_path: str = "/api/v1/auth"

    # ---- Rate limiting（Redis 固定視窗計數）----
    rate_limit_key_prefix: str = "jb-one:ratelimit"
    login_rate_limit_ip_max: int = Field(default=30, ge=1)
    login_rate_limit_account_max: int = Field(default=5, ge=1)
    login_rate_limit_window_seconds: int = Field(default=900, ge=1)
    refresh_rate_limit_ip_max: int = Field(default=60, ge=1)
    refresh_rate_limit_account_max: int = Field(default=30, ge=1)
    refresh_rate_limit_window_seconds: int = Field(default=300, ge=1)

    # ---- Entra ID SSO（OIDC Authorization Code Flow + PKCE，ADR-0013）----
    sso_enabled: bool = False
    entra_tenant_id: str | None = Field(
        default=None, description="Entra ID 目錄（tenant）ID，GUID；SSO_ENABLED=true 時必填"
    )
    entra_client_id: str | None = Field(default=None, description="應用程式（client）ID")
    entra_client_secret: SecretStr | None = Field(default=None, description="用戶端密碼")
    entra_authority_host: str = "https://login.microsoftonline.com"
    sso_redirect_uri: str | None = Field(
        default=None,
        description="Entra 應用程式註冊的 redirect URI，指向 /api/v1/auth/sso/callback",
    )
    frontend_url: str = Field(
        default="http://localhost:3000", description="SSO 完成或失敗後導回的前端網址"
    )
    sso_state_ttl_seconds: int = Field(default=600, ge=30, le=3600)
    sso_metadata_cache_ttl_seconds: int = Field(default=3600, ge=60, le=7 * 24 * 3600)
    sso_http_timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    sso_redis_key_prefix: str = "jb-one:sso"
    sso_state_cookie_name: str = "jb_one_sso_state"
    sso_rate_limit_ip_max: int = Field(default=30, ge=1)
    sso_rate_limit_window_seconds: int = Field(default=900, ge=1)

    # ---- 對話附件（P2-b）----
    attachment_root: str = Field(
        default="/data/attachments",
        description="附件存放目錄（compose volume `attachments`）；路徑用 uuid 分層，不用原檔名",
    )
    attachment_max_bytes: int = Field(default=20 * 1024 * 1024, ge=1, le=200 * 1024 * 1024)

    # ---- AI 任務進度 SSE（P2-c）----
    sse_ticket_ttl_seconds: int = Field(default=60, ge=5, le=600)
    sse_heartbeat_seconds: float = Field(default=15.0, gt=0, le=120)
    sse_redis_key_prefix: str = "jb-one:sse"

    # ---- 平台秘密加密（應用 repo 的 Agent token；app/core/crypto.py）----
    secrets_encryption_key: SecretStr | None = Field(
        default=None,
        description="加密平台內秘密的金鑰（至少 32 字元）；staging／production 必填",
    )

    # ---- 程式碼服務代理與簽章（P4-b #49；代理待 runtime #82 出現後搬過去）----
    service_signing_secret: SecretStr | None = Field(
        default=None,
        description=(
            "程式碼服務簽章的平台主金鑰（至少 32 字元）；staging／production 必填。"
            "部署時注入服務的是依應用衍生的金鑰，不是這個值"
        ),
    )
    service_proxy_timeout_seconds: float = Field(30.0, gt=0, le=300)
    service_proxy_max_body_bytes: int = Field(10 * 1024 * 1024, gt=0)

    # ---- n8n 編輯器反向代理（P6-a，#69；只放行 automation.manage）----
    n8n_proxy_ticket_ttl_seconds: int = Field(default=60, ge=5, le=600)
    n8n_proxy_session_ttl_seconds: int = Field(
        default=3600, ge=60, le=12 * 3600, description="代理 session cookie 的有效秒數"
    )
    n8n_proxy_timeout_seconds: float = Field(default=60.0, gt=0, le=600)
    automation_redis_key_prefix: str = "jb-one:automation"

    # ---- Metadata Runtime（#82）：api 呼叫 runtime 的內部介面（重設測試資料）----
    runtime_internal_url: str = Field(
        default="http://runtime:8001", description="runtime 的內部位址（compose 內部網路）"
    )
    runtime_internal_secret: SecretStr | None = Field(
        default=None,
        description=(
            "呼叫 runtime 內部介面（/runtime/internal/*）的共享密鑰，至少 32 字元；"
            "staging／production 必填，未設定時重設測試資料回 503 RUNTIME_NOT_CONFIGURED"
        ),
    )
    runtime_request_timeout_seconds: float = Field(30.0, gt=0, le=300)

    # ---- 發布申請（P5-e2 #77；ADR-0008）----
    release_require_qa_passed: bool = Field(
        default=True,
        description=(
            "發布閘門是否要求版本的 QA 結果為 passed（qa_status）；P5-b1（#75）起預設 true，"
            "設成 false 時 QA 不擋發布（只有緊急情況才關）"
        ),
    )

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

    @property
    def cors_origin_list(self) -> list[str]:
        return _split_origins(self.cors_origins)

    @field_validator("frontend_url", "entra_authority_host")
    @classmethod
    def _validate_base_url(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("必須以 http:// 或 https:// 開頭")
        if value.endswith("/"):
            raise ValueError("結尾不可有 /")
        return value

    @model_validator(mode="after")
    def _require_sso_settings_when_enabled(self) -> Self:
        if not self.sso_enabled:
            return self
        missing = [
            name.upper()
            for name in ("entra_tenant_id", "entra_client_id", "entra_client_secret")
            if not getattr(self, name)
        ]
        if not self.sso_redirect_uri:
            missing.append("SSO_REDIRECT_URI")
        if missing:
            raise ValueError("SSO_ENABLED=true 時必填：" + ", ".join(missing))
        try:
            uuid.UUID(str(self.entra_tenant_id))
        except ValueError:
            raise ValueError("ENTRA_TENANT_ID 必須是 tenant 的 GUID") from None
        if not str(self.sso_redirect_uri).startswith(("http://", "https://")):
            raise ValueError("SSO_REDIRECT_URI 必須以 http:// 或 https:// 開頭")
        return self

    @property
    def entra_client_secret_value(self) -> str:
        assert self.entra_client_secret is not None  # noqa: S101 - SSO 啟用時 validator 保證有值
        return self.entra_client_secret.get_secret_value()

    @field_validator(
        "secrets_encryption_key", "service_signing_secret", "runtime_internal_secret", mode="before"
    )
    @classmethod
    def _empty_encryption_key_is_unset(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator(
        "jwt_secret", "secrets_encryption_key", "service_signing_secret", "runtime_internal_secret"
    )
    @classmethod
    def _secret_length(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value()) < JWT_SECRET_MIN_LENGTH:
            raise ValueError(f"長度至少 {JWT_SECRET_MIN_LENGTH} 字元")
        return value

    @model_validator(mode="after")
    def _require_secret_outside_development(self) -> Self:
        if self.jwt_secret is None:
            if self.app_env in _SECRET_REQUIRED_ENVS:
                raise ValueError(f"JWT_SECRET 在 {self.app_env} 環境必填")
            self.jwt_secret = SecretStr(secrets.token_urlsafe(48))
        if self.secrets_encryption_key is None:
            if self.app_env in _SECRET_REQUIRED_ENVS:
                raise ValueError(f"SECRETS_ENCRYPTION_KEY 在 {self.app_env} 環境必填")
            self.secrets_encryption_key = SecretStr(secrets.token_urlsafe(48))
        if self.service_signing_secret is None:
            if self.app_env in _SECRET_REQUIRED_ENVS:
                raise ValueError(f"SERVICE_SIGNING_SECRET 在 {self.app_env} 環境必填")
            self.service_signing_secret = SecretStr(secrets.token_urlsafe(48))
        # runtime 內部密鑰沒有隨機預設值：api 與 runtime 要設成同一個值才有意義
        if self.runtime_internal_secret is None and self.app_env in _SECRET_REQUIRED_ENVS:
            raise ValueError(f"RUNTIME_INTERNAL_SECRET 在 {self.app_env} 環境必填")
        return self

    @model_validator(mode="after")
    def _require_integrations_key_outside_development(self) -> Self:
        if self.integrations_encryption_key is None and self.app_env in _SECRET_REQUIRED_ENVS:
            raise ValueError(f"INTEGRATIONS_ENCRYPTION_KEY 在 {self.app_env} 環境必填")
        return self

    @property
    def jwt_secret_value(self) -> str:
        assert self.jwt_secret is not None  # noqa: S101 - model validator 保證有值
        return self.jwt_secret.get_secret_value()

    @property
    def secrets_encryption_key_value(self) -> str:
        assert self.secrets_encryption_key is not None  # noqa: S101 - model validator 保證有值
        return self.secrets_encryption_key.get_secret_value()

    @field_validator("runtime_internal_url")
    @classmethod
    def _validate_runtime_url(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("必須以 http:// 或 https:// 開頭")
        return value.rstrip("/")

    @property
    def runtime_internal_secret_value(self) -> str | None:
        if self.runtime_internal_secret is None:
            return None
        return self.runtime_internal_secret.get_secret_value()

    @property
    def service_signing_secret_value(self) -> str:
        assert self.service_signing_secret is not None  # noqa: S101 - model validator 保證有值
        return self.service_signing_secret.get_secret_value()


RUNTIME_PASSWORD_PATTERN = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
RUNTIME_PASSWORD_STRICT_MIN_LENGTH = 16


class RuntimeRoleSettings(BaseSettings):
    """migration 0010 建立 `runtime`／`runtime_admin` 資料庫角色時用的密碼。

    只有 migrate 服務讀這兩個值：刻意不放進 api／worker 用的 `Settings`，
    讓 api、worker 拿不到 runtime 角色的密碼。
    """

    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    app_env: AppEnv = "development"
    runtime_db_password: SecretStr | None = None
    runtime_admin_db_password: SecretStr | None = None

    @field_validator("runtime_db_password", "runtime_admin_db_password", mode="before")
    @classmethod
    def _empty_is_unset(cls, value: object) -> object:
        return None if isinstance(value, str) and not value else value

    @field_validator("runtime_db_password", "runtime_admin_db_password")
    @classmethod
    def _password_format(cls, value: SecretStr | None) -> SecretStr | None:
        # 密碼會直接放進 ALTER ROLE 的字串字面值，所以只允許英數與 - _
        if value is not None and not RUNTIME_PASSWORD_PATTERN.fullmatch(value.get_secret_value()):
            raise ValueError("只能包含英數字、- 與 _，長度 8～128 字元")
        return value

    @model_validator(mode="after")
    def _require_outside_development(self) -> Self:
        if self.app_env not in _SECRET_REQUIRED_ENVS:
            return self
        for name in ("runtime_db_password", "runtime_admin_db_password"):
            value: SecretStr | None = getattr(self, name)
            if value is None:
                raise ValueError(f"{name.upper()} 在 {self.app_env} 環境必填")
            if len(value.get_secret_value()) < RUNTIME_PASSWORD_STRICT_MIN_LENGTH:
                raise ValueError(
                    f"{name.upper()} 在 {self.app_env} 環境長度至少 "
                    f"{RUNTIME_PASSWORD_STRICT_MIN_LENGTH} 字元"
                )
        return self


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


def load_runtime_role_settings() -> RuntimeRoleSettings:
    """讀取 runtime 資料庫角色的密碼設定（只給 migration 用）；錯誤訊息不含密碼。"""
    try:
        return RuntimeRoleSettings()
    except ValidationError as exc:
        raise ConfigurationError(_describe(exc)) from None
