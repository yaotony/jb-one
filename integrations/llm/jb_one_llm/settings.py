"""AI Gateway 的設定：一律由環境變數讀取。

API key 只在這裡讀（ADR-0004）：其他模組、agent-engine 都拿不到 key 的原文，
`GatewaySettings` 的 repr／序列化也只會顯示 `**********`。
"""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import (
    Field,
    SecretStr,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from jb_one_llm.masking import MaskRuleConfigError, rules_from_json
from jb_one_llm.pricing import PriceConfigError, parse_prices

# 預設價格（USD／每百萬 token，2026-09 官方定價）；以 ANTHROPIC_PRICES_JSON 覆寫，不用改程式。
DEFAULT_ANTHROPIC_PRICES_JSON = (
    '{"claude-sonnet-5-5": {"input": 2.0, "output": 10.0},'
    ' "claude-opus-5-5": {"input": 4.0, "output": 20.0}}'
)

# Embedding 預設價格（USD／每百萬 token；embedding 只有 input）。以 AI_EMBEDDING_PRICES_JSON 覆寫。
DEFAULT_EMBEDDING_PRICES_JSON = (
    '{"voyage-3.5": {"input": 0.06, "output": 0},'
    ' "voyage-3.5-lite": {"input": 0.02, "output": 0},'
    ' "voyage-3-large": {"input": 0.18, "output": 0},'
    ' "voyage-3": {"input": 0.06, "output": 0},'
    ' "text-embedding-3-small": {"input": 0.02, "output": 0},'
    ' "text-embedding-3-large": {"input": 0.13, "output": 0}}'
)
# 各 embedding 供應商的預設模型（AI_EMBEDDING_MODEL 未設定時使用）
DEFAULT_EMBEDDING_MODELS = {"voyage": "voyage-3.5", "openai": "text-embedding-3-small"}
# pgvector 的 HNSW 索引只支援 2000 維以內的 vector
EMBEDDING_MAX_DIMENSIONS = 2000

EmbeddingProviderName = Literal["voyage", "openai"]


class GatewayConfigurationError(RuntimeError):
    """設定格式錯誤；訊息只列變數名稱，不含變數值。"""


class GatewaySettings(BaseSettings):
    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    anthropic_api_key: SecretStr | None = Field(
        default=None, description="Anthropic API key；未設定時 provider 狀態為「未設定」"
    )
    anthropic_default_model: str = "claude-sonnet-5-5"
    anthropic_base_url: str | None = Field(
        default=None, description="一般不用設；測試或經內部 proxy 時才換"
    )
    anthropic_prices_json: str = DEFAULT_ANTHROPIC_PRICES_JSON
    usd_twd_rate: Decimal = Field(default=Decimal("32.0"), gt=0)

    ai_monthly_budget_twd: Decimal = Field(default=Decimal(3000), gt=0)
    ai_max_tokens_per_call: int = Field(default=64000, ge=1)
    ai_request_timeout_seconds: float = Field(default=120.0, gt=0, le=1800)
    ai_max_retries: int = Field(default=3, ge=0, le=10)
    ai_retry_base_delay_seconds: float = Field(default=1.0, ge=0, le=60)
    ai_retry_max_delay_seconds: float = Field(default=30.0, ge=0, le=300)
    ai_circuit_failure_threshold: int = Field(default=5, ge=1, le=100)
    ai_circuit_open_seconds: int = Field(default=60, ge=1, le=3600)
    ai_usage_cache_seconds: int = Field(default=60, ge=1, le=3600)
    ai_redis_key_prefix: str = "jb-one:ai"
    ai_mask_extra_rules_json: str = ""

    # 與 api／worker 共用同一個 APP_ENV；這裡只用來擋掉 production 啟用假 Provider
    app_env: str = "development"
    # 壓力測試與本機演練用的假 Provider（#50）：只在非 production 生效，預設關閉
    ai_fake_provider: bool = False
    ai_fake_provider_delay_seconds: float = Field(default=1.0, ge=0, le=60)

    @field_validator("ai_fake_provider")
    @classmethod
    def _fake_provider_not_in_production(cls, value: bool, info: ValidationInfo) -> bool:
        if value and str(info.data.get("app_env", "")).strip().lower() == "production":
            raise ValueError("AI_FAKE_PROVIDER 不可在 production 啟用")
        return value

    # ---- Embedding（P6-f，#70；ADR-0015）----
    ai_embedding_provider: EmbeddingProviderName = Field(
        default="voyage", description="產生知識庫向量的供應商（voyage｜openai）"
    )
    ai_embedding_model: str = Field(
        default="",
        description="未設定時依 provider：voyage → voyage-3.5、openai → text-embedding-3-small",
    )
    ai_embedding_dimensions: int = Field(
        default=1024,
        ge=1,
        le=EMBEDDING_MAX_DIMENSIONS,
        description="向量維度；必須和 migration 建立的 knowledge_chunks.embedding vector(N) 一致",
    )
    ai_embedding_max_batch: int = Field(
        default=64, ge=1, le=1000, description="單次 embed() 最多幾段文字"
    )
    ai_embedding_prices_json: str = DEFAULT_EMBEDDING_PRICES_JSON
    voyage_api_key: SecretStr | None = Field(
        default=None, description="Voyage AI API key；未設定時知識庫處理會失敗並標示原因"
    )
    voyage_base_url: str | None = Field(default=None, description="一般不用設；測試或內部 proxy")
    openai_api_key: SecretStr | None = Field(
        default=None,
        description="OpenAI API key（目前只用於 embedding）；未設定時 provider 為「未設定」",
    )
    openai_base_url: str | None = Field(
        default=None, description="選填；OpenAI 相容端點或內部 proxy，預設 https://api.openai.com"
    )

    @field_validator("anthropic_api_key", "voyage_api_key", "openai_api_key", mode="before")
    @classmethod
    def _empty_key_is_unset(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("openai_base_url", mode="before")
    @classmethod
    def _empty_base_url_is_unset(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @model_validator(mode="after")
    def _default_embedding_model(self) -> GatewaySettings:
        self.ai_embedding_model = (
            self.ai_embedding_model.strip() or DEFAULT_EMBEDDING_MODELS[self.ai_embedding_provider]
        )
        return self

    @field_validator("anthropic_prices_json", mode="before")
    @classmethod
    def _empty_prices_use_default(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return DEFAULT_ANTHROPIC_PRICES_JSON
        return value

    @field_validator("ai_embedding_prices_json", mode="before")
    @classmethod
    def _empty_embedding_prices_use_default(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return DEFAULT_EMBEDDING_PRICES_JSON
        return value

    @field_validator("anthropic_prices_json", "ai_embedding_prices_json")
    @classmethod
    def _validate_prices(cls, value: str) -> str:
        try:
            parse_prices(value)
        except PriceConfigError as exc:
            raise ValueError(str(exc)) from None
        return value

    @field_validator("ai_mask_extra_rules_json")
    @classmethod
    def _validate_mask_rules(cls, value: str) -> str:
        try:
            rules_from_json(value)
        except MaskRuleConfigError as exc:
            raise ValueError(str(exc)) from None
        return value

    @property
    def anthropic_configured(self) -> bool:
        return self.anthropic_api_key is not None

    @property
    def openai_configured(self) -> bool:
        return self.openai_api_key is not None

    @property
    def voyage_configured(self) -> bool:
        return self.voyage_api_key is not None


def load_gateway_settings(**overrides: object) -> GatewaySettings:
    try:
        return GatewaySettings(**overrides)  # type: ignore[arg-type]
    except ValidationError as exc:
        names = sorted({".".join(str(p) for p in e["loc"]).upper() for e in exc.errors()})
        raise GatewayConfigurationError("AI Gateway 設定格式錯誤：" + ", ".join(names)) from None
