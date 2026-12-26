"""Gitea client 的錯誤。

每個錯誤帶固定的 `code`（給平台記錄與回報），`message` 可以直接顯示給使用者，
**不可含任何 token、密碼或 Authorization header**（HTTP 實作只放 Gitea 回應的 message 摘要）。
"""

from __future__ import annotations


class GitError(Exception):
    code = "GIT_ERROR"

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class GitUnavailableError(GitError):
    """連不上 Gitea、逾時或 5xx：可以稍後重試。"""

    code = "GIT_UNAVAILABLE"


class GitNotFoundError(GitError):
    code = "GIT_NOT_FOUND"


class GitConflictError(GitError):
    """名稱已存在、內容版本衝突等（409／422）。"""

    code = "GIT_CONFLICT"


class GitPermissionError(GitError):
    """管理 token 無效或權限不足（401／403）。"""

    code = "GIT_PERMISSION_DENIED"


class GitProtectedBranchError(GitPermissionError):
    """直接寫入受保護的分支（main 禁止直接 push，ADR-0006）。"""

    code = "GIT_BRANCH_PROTECTED"


class GitMergeBlockedError(GitError):
    """PR 不能合併：必要的狀態檢查尚未通過、或有衝突（Gitea 回 405）。"""

    code = "GIT_MERGE_BLOCKED"


class GitRequestError(GitError):
    """其他 4xx：呼叫端參數有誤。"""

    code = "GIT_REQUEST_REJECTED"
