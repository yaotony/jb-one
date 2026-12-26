"""Sandbox 的錯誤。訊息給人看（會寫進建置結果與日誌），不含憑證。"""

from __future__ import annotations


class SandboxError(RuntimeError):
    """所有 Sandbox 錯誤的基底。`details` 是給人看的重點錯誤行（已遮掉秘密）。"""

    code = "SANDBOX_ERROR"

    def __init__(self, message: str, *, details: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.message = message
        self.details = details


class SandboxBuildError(SandboxError):
    """服務本身建不起來（Dockerfile 錯、相依套件不在 base image 的離線快取、逾時）。"""

    code = "SANDBOX_BUILD_FAILED"


class SandboxSourceError(SandboxError):
    """取不到服務的原始碼（目錄不存在、檔案太多或太大、不是 UTF-8）。"""

    code = "SANDBOX_SOURCE_INVALID"


class SandboxUnavailableError(SandboxError):
    """平台這一端的問題（Docker daemon 連不上、base image 不存在）：不是服務程式碼的錯。"""

    code = "SANDBOX_UNAVAILABLE"
