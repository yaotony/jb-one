"""從應用 repo 取出某個 commit 的服務目錄（只透過 `GitClient`，sandbox-worker 用 Agent token）。"""

from __future__ import annotations

import posixpath

from jb_one_git import GitClient, GitError, GitNotFoundError
from jb_one_sandbox.errors import SandboxSourceError, SandboxUnavailableError


def _safe_relative(path: str) -> str | None:
    normalized = posixpath.normpath(path)
    if normalized.startswith(("../", "/")) or normalized in ("..", "."):
        return None
    return normalized


async def fetch_service_source(
    git: GitClient,
    repo: str,
    commit: str,
    directory: str,
    *,
    max_files: int = 2000,
    max_bytes: int = 20 * 1024 * 1024,
) -> dict[str, str]:
    """回傳 {服務目錄相對路徑: 內容}。

    目錄不存在、超過上限或有非 UTF-8 檔案丟 `SandboxSourceError`。
    """
    prefix = directory.strip("/") + "/"
    try:
        tree = await git.get_tree(repo, commit)
    except GitNotFoundError:
        raise SandboxSourceError(f"找不到 commit {commit[:12]}（repo {repo}）") from None
    except GitError as exc:
        raise SandboxUnavailableError(f"讀取應用 repo 失敗：{exc.message}") from None
    blobs = [entry for entry in tree if entry.type == "blob" and entry.path.startswith(prefix)]
    if not blobs:
        raise SandboxSourceError(f"commit {commit[:12]} 沒有服務目錄 {prefix.rstrip('/')}/")
    if len(blobs) > max_files:
        raise SandboxSourceError(f"服務目錄有 {len(blobs)} 個檔案，超過上限 {max_files}")
    files: dict[str, str] = {}
    total = 0
    for entry in sorted(blobs, key=lambda e: e.path):
        relative = _safe_relative(entry.path[len(prefix) :])
        if relative is None:
            raise SandboxSourceError(f"不合法的檔案路徑：{entry.path}")
        try:
            content = await git.read_file(repo, entry.path, commit)
        except UnicodeDecodeError:
            raise SandboxSourceError(
                f"{entry.path} 不是 UTF-8 文字檔（服務目錄只能放文字檔）"
            ) from None
        except GitError as exc:
            raise SandboxUnavailableError(f"讀取 {entry.path} 失敗：{exc.message}") from None
        total += len(content.encode("utf-8"))
        if total > max_bytes:
            raise SandboxSourceError(f"服務目錄超過 {max_bytes // (1024 * 1024)} MB 上限")
        files[relative] = content
    return files
