"""Gitea client 的輸入與輸出型別（與 HTTP 實作、假實作共用）。

repo 一律以 `owner/name`（Gitea 的 full_name）表示，例如 `jb-one-apps/it_request_a1b2c3`。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

StatusState = Literal["pending", "success", "error", "failure", "warning"]
MergeMethod = Literal["merge", "squash", "rebase"]
TreeEntryType = Literal["blob", "tree", "commit"]


@dataclass(frozen=True)
class RepoInfo:
    full_name: str
    owner: str
    name: str
    default_branch: str
    clone_url: str = ""
    html_url: str = ""


@dataclass(frozen=True)
class TreeEntry:
    path: str
    type: TreeEntryType
    sha: str
    size: int = 0


@dataclass(frozen=True)
class CommitInfo:
    sha: str
    branch: str


@dataclass(frozen=True)
class PullRequest:
    number: int
    title: str
    head: str
    base: str
    head_sha: str
    state: Literal["open", "closed"]
    merged: bool = False
    merge_commit_sha: str | None = None
    html_url: str = ""


@dataclass(frozen=True)
class BranchProtection:
    branch: str
    push_enabled: bool
    status_check_enabled: bool
    required_status_contexts: tuple[str, ...] = ()


@dataclass(frozen=True)
class RepoToken:
    """限定單一 repo 的 Agent 憑證。

    `token` 是秘密：只能加密後存放，不可寫進日誌、稽核或 API 回應（repr 也遮掉）。
    """

    username: str
    name: str
    token: str = field(repr=False)
    scopes: tuple[str, ...] = ()
