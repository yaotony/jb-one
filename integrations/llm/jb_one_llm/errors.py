"""Gateway 的錯誤。

- `ProviderError`：Provider 實作丟出，Gateway 依 `kind` 決定要不要重試、算不算熔斷失敗。
- `GatewayError` 子類：Gateway 對呼叫端丟出，帶固定的 `code` 與建議的 HTTP 狀態碼。
  訊息會直接給使用者看，不可含 API key、遮罩前原文或供應商回應的原始內容。
"""

from __future__ import annotations

from typing import Literal

ProviderErrorKind = Literal["rate_limit", "server", "timeout", "bad_request", "auth"]


class ProviderError(Exception):
    """Provider 呼叫失敗。`retryable`：429 與 5xx 會退避重試；逾時與 4xx 不重試。"""

    def __init__(
        self,
        kind: ProviderErrorKind,
        message: str,
        *,
        status_code: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.status_code = status_code
        self.retry_after = retry_after

    @property
    def retryable(self) -> bool:
        return self.kind in ("rate_limit", "server")

    @property
    def counts_as_failure(self) -> bool:
        """熔斷器的「失敗」：供應商本身出問題（5xx、連線、逾時）。429 與 4xx 不算。"""
        return self.kind in ("server", "timeout")


class GatewayError(Exception):
    code: str = "AI_GATEWAY_ERROR"
    http_status: int = 502

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class BudgetExceededError(GatewayError):
    """每月成本上限或任務預算不足。"""

    code = "AI_BUDGET_EXCEEDED"
    http_status = 402


class MaxTokensExceededError(GatewayError):
    code = "AI_MAX_TOKENS_EXCEEDED"
    http_status = 422


class ProviderNotConfiguredError(GatewayError):
    code = "AI_PROVIDER_NOT_CONFIGURED"
    http_status = 503


class ProviderNotImplementedError(GatewayError):
    code = "AI_PROVIDER_NOT_IMPLEMENTED"
    http_status = 501


class CircuitOpenError(GatewayError):
    code = "AI_CIRCUIT_OPEN"
    http_status = 503

    def __init__(self, message: str, *, retry_after: int) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class ProviderRateLimitedError(GatewayError):
    code = "AI_PROVIDER_RATE_LIMITED"
    http_status = 429


class ProviderUnavailableError(GatewayError):
    code = "AI_PROVIDER_UNAVAILABLE"
    http_status = 502


class ProviderTimeoutError(GatewayError):
    code = "AI_PROVIDER_TIMEOUT"
    http_status = 504


class ProviderRequestError(GatewayError):
    """請求被供應商拒絕（4xx，例如模型名稱錯誤、key 無效）。"""

    code = "AI_PROVIDER_REJECTED"
    http_status = 502
