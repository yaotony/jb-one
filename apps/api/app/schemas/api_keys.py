"""應用對外 API 金鑰、呼叫紀錄與可核發權限碼的 schema（P6-d2 #67）。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.models.api_key import RATE_LIMIT_MAX, RATE_LIMIT_MIN
from app.schemas.project import UserRef

ApiKeyEnvironment = Literal["test", "production"]
ApiKeyStatus = Literal["active", "revoked", "expired"]
NAME_MAX_LENGTH = 100
PERMISSIONS_MAX = 200


class ApiKeyCreate(BaseModel):
    environment: ApiKeyEnvironment
    name: str = Field(
        min_length=1, max_length=NAME_MAX_LENGTH, description="用途，例如「ERP 同步」"
    )
    permissions: list[str] = Field(
        min_length=1,
        max_length=PERMISSIONS_MAX,
        description="權限碼 `<實體>:<動作>`；update、delete 要同時有該實體的 read",
    )
    rate_limit_per_minute: int = Field(default=60, ge=RATE_LIMIT_MIN, le=RATE_LIMIT_MAX)
    expires_at: datetime | None = Field(
        default=None, description="到期時間（必須是未來、最多兩年內）；null＝不過期"
    )

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("名稱不可空白")
        return stripped


class ApiKeyData(BaseModel):
    """一把金鑰（**沒有**明文與雜湊）。"""

    id: uuid.UUID
    application_id: uuid.UUID
    environment: ApiKeyEnvironment
    name: str
    key_prefix: str = Field(description="金鑰開頭，辨識用，例如 `jbk_test_AbCd1234`")
    permissions: list[str]
    rate_limit_per_minute: int
    expires_at: datetime | None
    status: ApiKeyStatus
    created_at: datetime
    created_by: UserRef | None
    revoked_at: datetime | None
    revoked_by: UserRef | None
    last_used_at: datetime | None


class ApiKeyCreated(BaseModel):
    key: ApiKeyData
    secret: str = Field(description="金鑰明文，**只在這個回應出現一次**，平台不保存")


class ApiKeyRef(BaseModel):
    id: uuid.UUID
    name: str
    key_prefix: str


class ApiCallData(BaseModel):
    id: uuid.UUID
    key: ApiKeyRef
    environment: ApiKeyEnvironment
    occurred_at: datetime
    method: str
    path: str
    status: int
    duration_ms: int
    source_ip: str | None
    request_id: str | None


class ApiPermissionOption(BaseModel):
    code: str = Field(description="`<實體>:<動作>`")
    entity: str
    entity_name: str
    action: Literal["read", "create", "update", "delete"]


class ApiPermissionsData(BaseModel):
    environment: ApiKeyEnvironment
    version: int | None = Field(description="這個環境目前的版本號；還沒部署是 null")
    options: list[ApiPermissionOption] = Field(
        description="這個環境目前版本的 DSL 允許核發的權限碼（至少一個應用角色有的動作）"
    )
