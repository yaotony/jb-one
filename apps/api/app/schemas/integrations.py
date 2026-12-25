"""外部連線（P6-d，#61）的請求／回應 schema。前端型別：packages/shared-types/src/integrations.ts。

- 回應**絕不**含憑證：只有 `credentials_set`（是否已設定）與 `credential_hint`（末 4 碼）。
- config 依 `type` 驗證，所有 config model 都是 `extra="forbid"`：
  秘密（password、token、api_key…）不可以放進 config，只能走 `secret` 欄位。
- 驗證失敗的 details 只有 `loc`／`msg`／`type`，不回 input 值。
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)

ConnectionType = Literal["http", "smtp", "teams_webhook", "database"]
ConnectionStatus = Literal["active", "disabled"]
SecretRequirement = Literal["required", "forbidden", "optional"]

SECRET_MAX_LENGTH = 4096
_HEADER_NAME = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+$")
_HOST = re.compile(r"^[^\s/@#?]+$")

Host = Annotated[str, Field(min_length=1, max_length=255, pattern=_HOST.pattern)]
Port = Annotated[int, Field(ge=1, le=65535)]


class HttpConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: str = Field(min_length=1, max_length=2000)
    auth_mode: Literal["none", "api_key_header", "bearer", "basic"] = "none"
    header_name: str | None = None
    username: str | None = Field(default=None, max_length=200)
    verify_tls: bool = True

    @field_validator("base_url")
    @classmethod
    def _base_url(cls, value: str) -> str:
        if "#" in value:
            raise ValueError("網址不可包含 #")
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("必須是 http:// 或 https:// 開頭的網址")
        if "@" in parts.netloc:
            raise ValueError("網址不可包含帳號密碼")
        return value

    @field_validator("header_name")
    @classmethod
    def _header_name(cls, value: str | None) -> str | None:
        if value is not None and not _HEADER_NAME.fullmatch(value):
            raise ValueError("Header 名稱只能用英數字與 -（最多 64 字元）")
        return value

    @model_validator(mode="after")
    def _auth_fields(self) -> HttpConfig:
        if self.auth_mode == "api_key_header" and not self.header_name:
            raise ValueError("認證方式為 api_key_header 時 header_name 必填")
        if self.auth_mode == "basic" and not self.username:
            raise ValueError("認證方式為 basic 時 username 必填")
        return self


class SmtpConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: Host
    port: Port = 587
    security: Literal["starttls", "ssl", "none"] = "starttls"
    username: str | None = Field(default=None, max_length=200)
    from_address: str = Field(min_length=3, max_length=320)

    @field_validator("from_address")
    @classmethod
    def _from_address(cls, value: str) -> str:
        if not _EMAIL.fullmatch(value):
            raise ValueError("寄件人必須是 email 格式")
        return value


class TeamsWebhookConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel_label: str | None = Field(default=None, max_length=100)


class DatabaseConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["postgresql", "mssql"]
    host: Host
    port: Port
    database: str = Field(min_length=1, max_length=200)
    username: str = Field(min_length=1, max_length=200)
    ssl_mode: Literal["disable", "prefer", "require"] = "prefer"


CONFIG_MODELS: dict[str, type[BaseModel]] = {
    "http": HttpConfig,
    "smtp": SmtpConfig,
    "teams_webhook": TeamsWebhookConfig,
    "database": DatabaseConfig,
}


class ConfigInvalidError(ValueError):
    """config 驗證失敗；`errors` 只有 loc／msg／type，不含 input。"""

    def __init__(self, errors: list[dict[str, Any]]) -> None:
        super().__init__("連線設定驗證失敗")
        self.errors = errors


def validate_config(type_: str, config: dict[str, Any]) -> dict[str, Any]:
    """依類型驗證 config，回傳正規化後的 dict（補預設值）；失敗丟 ConfigInvalidError。"""
    model = CONFIG_MODELS[type_]
    try:
        parsed = model.model_validate(config)
    except ValidationError as exc:
        raise ConfigInvalidError(
            [
                {
                    "loc": ["body", "config", *item["loc"]],
                    "msg": item["msg"],
                    "type": item["type"],
                }
                for item in exc.errors()
            ]
        ) from None
    return parsed.model_dump(mode="json")


def secret_requirement(type_: str, config: dict[str, Any]) -> SecretRequirement:
    """這個類型／設定下，憑證（secret）是必填、不可有，還是可有可無。"""
    if type_ == "http":
        return "forbidden" if config.get("auth_mode", "none") == "none" else "required"
    if type_ == "smtp":
        return "required" if config.get("username") else "forbidden"
    if type_ in ("teams_webhook", "database"):
        return "required"
    return "optional"


def validate_secret_value(type_: str, secret: str) -> None:
    """憑證內容本身的格式檢查；錯誤訊息不含值。"""
    if type_ == "teams_webhook" and not secret.startswith("https://"):
        raise ValueError("Webhook URL 必須以 https:// 開頭")


_NameStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


def _dedupe(ids: list[uuid.UUID]) -> list[uuid.UUID]:
    return list(dict.fromkeys(ids))


class ConnectionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: _NameStr
    type: ConnectionType
    config: dict[str, Any] = Field(default_factory=dict)
    secret: SecretStr | None = Field(default=None, repr=False)
    allowed_project_ids: list[uuid.UUID] = Field(default_factory=list)
    status: ConnectionStatus = "active"

    @field_validator("allowed_project_ids")
    @classmethod
    def _unique_ids(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        return _dedupe(value)

    @field_validator("secret")
    @classmethod
    def _secret_length(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not 1 <= len(value.get_secret_value()) <= SECRET_MAX_LENGTH:
            raise ValueError(f"長度必須是 1 到 {SECRET_MAX_LENGTH} 字元")
        return value


class ConnectionUpdate(BaseModel):
    """`PATCH`：全部欄位選填；不能改 `type`（送了就是 422）；config 整份取代。"""

    model_config = ConfigDict(extra="forbid")

    name: _NameStr | None = None
    config: dict[str, Any] | None = None
    secret: SecretStr | None = Field(default=None, repr=False)
    allowed_project_ids: list[uuid.UUID] | None = None
    status: ConnectionStatus | None = None

    @field_validator("allowed_project_ids")
    @classmethod
    def _unique_ids(cls, value: list[uuid.UUID] | None) -> list[uuid.UUID] | None:
        return None if value is None else _dedupe(value)

    @field_validator("secret")
    @classmethod
    def _secret_length(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not 1 <= len(value.get_secret_value()) <= SECRET_MAX_LENGTH:
            raise ValueError(f"長度必須是 1 到 {SECRET_MAX_LENGTH} 字元")
        return value


class ConnectionItem(BaseModel):
    """連線資料。沒有任何憑證欄位：只有是否已設定與末 4 碼提示。"""

    id: uuid.UUID
    name: str
    type: ConnectionType
    status: ConnectionStatus
    config: dict[str, Any]
    credentials_set: bool
    credential_hint: str | None
    allowed_project_ids: list[uuid.UUID]
    last_tested_at: datetime | None
    last_test_ok: bool | None
    last_test_message: str | None
    created_by: uuid.UUID | None
    updated_by: uuid.UUID | None
    created_at: datetime
    updated_at: datetime


class ConnectionTestResult(BaseModel):
    ok: bool
    message: str
    latency_ms: int | None
    tested_at: datetime


class ResolvedConnection(BaseModel):
    """內部 resolve 端點的回應：唯一會帶明文憑證的地方（只給 n8n 等內部服務）。"""

    connection_id: uuid.UUID
    name: str
    type: ConnectionType
    config: dict[str, Any]
    credentials: dict[str, str]


# ---- 平台代 n8n 呼叫 HTTP 外部連線（#63，內部簽章）----

InvokeMethod = Literal["GET", "POST", "PUT", "PATCH", "DELETE"]


class InvokeRequest(BaseModel):
    """`POST /connections/{id}/invoke`：path 接在連線的 base_url 後面；query 另外帶。"""

    model_config = ConfigDict(extra="forbid")

    project_id: uuid.UUID
    method: InvokeMethod = "GET"
    path: str = Field(default="/", max_length=2000)
    query: dict[str, str | int | float | bool] | None = None
    body: Any = None
    flow_id: uuid.UUID | None = None
    event_id: uuid.UUID | None = None

    @field_validator("path")
    @classmethod
    def _safe_path(cls, value: str) -> str:
        if "://" in value or value.startswith("//") or "\\" in value:
            raise ValueError("path 只能是相對路徑（不可含主機）")
        if "?" in value or "#" in value:
            raise ValueError("path 不可含 ? 或 #（query 請放 query 欄位）")
        if any(ch in value for ch in "\r\n\t") or ".." in value.split("/"):
            raise ValueError("path 含不允許的字元或 .. 片段")
        lowered = value.lower()
        if any(token in lowered for token in ("%2e%2e", "%2f", "%5c")):
            raise ValueError("path 不可含編碼過的 / \\ 或 ..")
        return value


class InvokeResult(BaseModel):
    status_code: int
    ok: bool
    content_type: str | None
    body: Any
    truncated: bool
