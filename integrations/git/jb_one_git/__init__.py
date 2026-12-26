"""內部 Gitea client（ADR-0006）。

平台只透過 `GitClient` 介面碰 Gitea：`GiteaClient` 是 HTTP 實作，
`jb_one_git.testing.FakeGitClient` 是記憶體假實作（測試注入）。
"""

from jb_one_git.client import GitClient
from jb_one_git.diff import CommitDiff, FileDiff, diff_commits
from jb_one_git.errors import (
    GitConflictError,
    GitError,
    GitMergeBlockedError,
    GitNotFoundError,
    GitPermissionError,
    GitProtectedBranchError,
    GitRequestError,
    GitUnavailableError,
)
from jb_one_git.gitea import AGENT_TOKEN_SCOPES, GiteaClient, agent_username
from jb_one_git.settings import (
    DEFAULT_STATUS_CONTEXT,
    GitConfigurationError,
    GiteaSettings,
    load_gitea_settings,
)
from jb_one_git.types import (
    BranchProtection,
    CommitInfo,
    MergeMethod,
    PullRequest,
    RepoInfo,
    RepoToken,
    StatusState,
    TreeEntry,
)


def build_git_client(settings: GiteaSettings) -> GitClient | None:
    """GITEA_URL 與 GITEA_ADMIN_TOKEN 都有設定才建立 HTTP client，否則回 None（不建 repo）。"""
    if not settings.configured:
        return None
    return GiteaClient(settings)


__all__ = [
    "AGENT_TOKEN_SCOPES",
    "DEFAULT_STATUS_CONTEXT",
    "BranchProtection",
    "CommitDiff",
    "CommitInfo",
    "FileDiff",
    "GitClient",
    "GitConfigurationError",
    "GitConflictError",
    "GitError",
    "GitMergeBlockedError",
    "GitNotFoundError",
    "GitPermissionError",
    "GitProtectedBranchError",
    "GitRequestError",
    "GitUnavailableError",
    "GiteaClient",
    "GiteaSettings",
    "MergeMethod",
    "PullRequest",
    "RepoInfo",
    "RepoToken",
    "StatusState",
    "TreeEntry",
    "agent_username",
    "build_git_client",
    "diff_commits",
    "load_gitea_settings",
]
