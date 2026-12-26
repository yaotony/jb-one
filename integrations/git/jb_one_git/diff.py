"""兩個 commit 之間的檔案差異（P4-f #54 的版本比較用）。

`GitClient.get_diff` 只能取 PR 的 diff；版本比較要比的是兩個 `app_versions.git_commit_hash`，
所以這裡只用介面既有的 `get_tree`（blob sha）與 `read_file` 算出差異：sha 不同的檔案才讀內容，
再用 difflib 產生 unified diff。HTTP 實作與假實作行為一致，不需要新的 Gitea API。

上限：檔案數（`max_files`）與單檔大小（`max_file_bytes`）。超過時該檔只回狀態、不回 diff，
並在結果標 `truncated`。
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass
from typing import Literal

from jb_one_git.client import GitClient
from jb_one_git.errors import GitNotFoundError

FileStatus = Literal["added", "modified", "deleted"]


@dataclass(frozen=True)
class FileDiff:
    """一個檔案的差異。`path` 相對於 repo 根目錄；`diff` 是 unified diff（太大時為空字串）。"""

    path: str
    status: FileStatus
    diff: str
    truncated: bool = False


@dataclass(frozen=True)
class CommitDiff:
    files: list[FileDiff]
    truncated: bool


def _under(path: str, prefix: str) -> bool:
    if not prefix:
        return True
    prefix = prefix.strip("/") + "/"
    return path.startswith(prefix)


async def _blobs(git: GitClient, repo: str, ref: str | None, prefix: str) -> dict[str, str]:
    if ref is None:
        return {}
    try:
        entries = await git.get_tree(repo, ref)
    except GitNotFoundError:
        return {}
    return {e.path: e.sha for e in entries if e.type == "blob" and _under(e.path, prefix)}


async def _content(git: GitClient, repo: str, path: str, ref: str | None) -> str:
    if ref is None:
        return ""
    try:
        return await git.read_file(repo, path, ref)
    except GitNotFoundError:
        return ""


async def diff_commits(
    git: GitClient,
    repo: str,
    base: str | None,
    head: str | None,
    *,
    prefix: str = "",
    max_files: int = 200,
    max_file_bytes: int = 200_000,
) -> CommitDiff:
    """`base` → `head` 之間、路徑在 `prefix/` 底下的檔案差異（依路徑排序）。

    `base` 或 `head` 為 None 表示「沒有這個版本」（例如第一個有程式碼的版本），
    對應的一邊視為空。
    """
    before = await _blobs(git, repo, base, prefix)
    after = await _blobs(git, repo, head, prefix)
    changed = sorted(p for p in set(before) | set(after) if before.get(p) != after.get(p))
    truncated = len(changed) > max_files
    files: list[FileDiff] = []
    for path in changed[:max_files]:
        status: FileStatus = (
            "added" if path not in before else "deleted" if path not in after else "modified"
        )
        old = await _content(git, repo, path, base) if path in before else ""
        new = await _content(git, repo, path, head) if path in after else ""
        if len(old.encode()) + len(new.encode()) > max_file_bytes:
            files.append(FileDiff(path, status, "", truncated=True))
            truncated = True
            continue
        diff = "".join(
            difflib.unified_diff(
                old.splitlines(keepends=True),
                new.splitlines(keepends=True),
                fromfile=f"a/{path}" if path in before else "/dev/null",
                tofile=f"b/{path}" if path in after else "/dev/null",
            )
        )
        files.append(FileDiff(path, status, diff))
    return CommitDiff(files=files, truncated=truncated)
