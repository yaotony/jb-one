"""統一回應格式（規格書 6.1）。前端 packages/shared-types 的型別與這裡對齊。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class SuccessResponse[DataT](BaseModel):
    success: bool = True
    data: DataT
    meta: dict[str, Any] = Field(default_factory=dict)


class ErrorBody(BaseModel):
    code: str
    message: str
    details: list[Any] = Field(default_factory=list)


class ErrorResponse(BaseModel):
    success: bool = False
    error: ErrorBody


class ErrorCode:
    """錯誤代碼常數，API 文件與前端都依這些字串判斷。"""

    VALIDATION_ERROR = "VALIDATION_ERROR"
    UNAUTHORIZED = "UNAUTHORIZED"
    FORBIDDEN = "FORBIDDEN"
    INVALID_CREDENTIALS = "INVALID_CREDENTIALS"
    INVALID_CURRENT_PASSWORD = "INVALID_CURRENT_PASSWORD"  # noqa: S105 - 錯誤代碼，不是密碼
    RATE_LIMITED = "RATE_LIMITED"
    NOT_FOUND = "NOT_FOUND"
    CONFLICT = "CONFLICT"
    METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"
    HTTP_ERROR = "HTTP_ERROR"
    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    # AI Gateway（jb_one_llm.errors 的 code；HTTP 狀態碼也由 Gateway 決定）
    AI_BUDGET_EXCEEDED = "AI_BUDGET_EXCEEDED"
    AI_MAX_TOKENS_EXCEEDED = "AI_MAX_TOKENS_EXCEEDED"
    AI_PROVIDER_NOT_CONFIGURED = "AI_PROVIDER_NOT_CONFIGURED"
    AI_PROVIDER_NOT_IMPLEMENTED = "AI_PROVIDER_NOT_IMPLEMENTED"
    AI_CIRCUIT_OPEN = "AI_CIRCUIT_OPEN"
    AI_PROVIDER_RATE_LIMITED = "AI_PROVIDER_RATE_LIMITED"
    AI_PROVIDER_UNAVAILABLE = "AI_PROVIDER_UNAVAILABLE"
    AI_PROVIDER_TIMEOUT = "AI_PROVIDER_TIMEOUT"
    AI_PROVIDER_REJECTED = "AI_PROVIDER_REJECTED"
    # AI 任務（#29）
    AI_MONTHLY_BUDGET_EXCEEDED = "AI_MONTHLY_BUDGET_EXCEEDED"
    AI_RETRY_LIMIT_REACHED = "AI_RETRY_LIMIT_REACHED"
    # 應用 repo（Gitea，#47）
    GIT_NOT_CONFIGURED = "GIT_NOT_CONFIGURED"
    GIT_PROVISION_FAILED = "GIT_PROVISION_FAILED"
    # 程式碼服務代理（#49）
    SERVICE_NOT_DEPLOYED = "SERVICE_NOT_DEPLOYED"
    SERVICE_UNREACHABLE = "SERVICE_UNREACHABLE"
    SERVICE_TIMEOUT = "SERVICE_TIMEOUT"
    SERVICE_SIGNATURE_REJECTED = "SERVICE_SIGNATURE_REJECTED"
    PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
    # 維運：白名單修復（#57）
    REMEDIATION_ACTION_UNKNOWN = "REMEDIATION_ACTION_UNKNOWN"
    # Application DSL 驗證失敗（#81）：details 帶 JSON 路徑（path、code、message）
    DSL_INVALID = "DSL_INVALID"
