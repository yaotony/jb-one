"""Gitea client 介面（ADR-0006）。

平台只透過這個介面碰 Gitea：HTTP 實作在 `gitea.py`，記憶體假實作在 `testing.py`（測試注入）。
所有方法都是 async；失敗一律丟 `jb_one_git.errors.GitError` 的子類。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Protocol, runtime_checkable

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


@runtime_checkable
class GitClient(Protocol):
    async def create_repo(self, name: str, *, description: str = "") -> RepoInfo:
        """在平台的 organization 底下建立私有 repo（含初始 commit，預設分支 main）。

        已存在時回傳既有 repo（冪等，供重試使用）。
        """
        ...

    async def get_tree(self, repo: str, ref: str = "main") -> list[TreeEntry]:
        """遞迴列出 `ref`（分支名稱或 commit sha）的所有檔案與目錄。"""
        ...

    async def resolve_ref(self, repo: str, ref: str) -> str:
        """分支名稱或 commit sha → commit sha；不存在丟 `GitNotFoundError`（P4-c #51）。"""
        ...

    async def read_file(self, repo: str, path: str, ref: str = "main") -> str:
        """讀取文字檔內容（UTF-8）；不存在丟 `GitNotFoundError`。"""
        ...

    async def commit_files(
        self,
        repo: str,
        branch: str,
        files: Mapping[str, str | None],
        message: str,
        *,
        base_branch: str = "main",
    ) -> CommitInfo:
        """在 `branch` 上做一個 commit：值是新內容，`None` 表示刪除。

        `branch` 不存在時從 `base_branch` 開出來。寫入受保護分支會失敗：HTTP 實作是 Gitea
        回 403 對應的 `GitPermissionError`，假實作丟它的子類 `GitProtectedBranchError`；
        呼叫端請以 `GitPermissionError` 判斷。
        """
        ...

    async def open_pr(
        self, repo: str, *, head: str, base: str = "main", title: str, body: str = ""
    ) -> PullRequest: ...

    async def get_pr(self, repo: str, number: int) -> PullRequest:
        """查詢 PR 目前的狀態（P4-f #54：合併前確認是否已被合併或關閉）。

        不存在丟 `GitNotFoundError`。
        """
        ...

    async def get_diff(self, repo: str, number: int) -> str:
        """PR 的 unified diff。"""
        ...

    async def comment_pr(self, repo: str, number: int, body: str) -> int:
        """在 PR 留言，回傳留言 id。"""
        ...

    async def merge_pr(
        self,
        repo: str,
        number: int,
        *,
        method: MergeMethod = "merge",
        message: str | None = None,
        force: bool = False,
        head_commit_id: str | None = None,
    ) -> PullRequest:
        """合併 PR；必要狀態檢查未通過丟 `GitMergeBlockedError`。

        `head_commit_id`（P4-f #54）：只在 PR 的 head 仍是這個 commit 時才合併，否則丟
        `GitConflictError`（Gitea 回 409）。平台的合併閘門確認過哪個 commit，就只合併那個 commit。

        `force=True`（P4-f #54）：以管理 token 略過 Gitea 分支保護的檢查
        （狀態檢查、分支落後 base）。
        只給平台的合併閘門用：呼叫前平台已自己確認每個服務最新建置 passed、建置的 commit 就是
        分支 head；依序合併多個 PR 時，後面的 PR 一定落後 main（`block_on_outdated_branch`），
        不用 force 會被擋。
        """
        ...

    async def set_status(
        self,
        repo: str,
        sha: str,
        state: StatusState,
        *,
        context: str,
        description: str = "",
        target_url: str | None = None,
    ) -> None:
        """設定 commit 的狀態檢查（平台的建置與檢查結果寫在這裡）。"""
        ...

    async def protect_branch(
        self, repo: str, branch: str = "main", *, required_status_contexts: Sequence[str] = ()
    ) -> BranchProtection:
        """分支保護：禁止直接 push、合併前必須通過列出的狀態檢查。已存在時更新（冪等）。"""
        ...

    async def create_repo_token(self, repo: str) -> RepoToken:
        """產生只能存取這個 repo 的 Agent token。

        做法：每個 repo 一個專屬的受限（restricted）Gitea 帳號，只被加為該 repo 的 write
        協作者，token scope 只有 `write:repository`、`write:issue`（PR 留言）。
        重複呼叫會產生新 token，並撤銷同帳號先前產生的 Agent token（只有最新一把有效）。
        """
        ...

    async def aclose(self) -> None: ...
