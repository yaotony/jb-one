"""兩個應用版本的比較（P4-f #54，`GET /applications/{id}/versions/compare?from=&to=`）。

- **程式碼服務**：兩版 `services` 的聯集逐一比較 image digest；commit 不同時用
  `jb_one_git.diff_commits` 比較兩版 `git_commit_hash` 之間、該服務目錄底下的檔案差異
  （`GitClient.get_diff` 只能取 PR 的 diff，所以改用 get_tree＋read_file 算出 unified diff）。
- **DSL**：直接比較兩版 `app_versions.dsl` 的 JSON（物件依 key、陣列依索引），回每個不同的
  JSON 路徑（最多 `MAX_DSL_CHANGES` 筆）。

Gitea 用平台的管理 client（`app.state.git_client`）讀取；沒有設定 Gitea 而又需要檔案差異時回 503。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import AppVersion
from app.schemas.application import (
    DslChangeData,
    FileDiffData,
    ServiceDiffData,
    VersionCompareData,
    VersionRef,
)
from app.schemas.common import ErrorCode
from app.services.applications import ApplicationAccess
from jb_one_git import GitClient, GitError, diff_commits

logger = get_logger(__name__)

MAX_DSL_CHANGES = 500
MAX_FILES_PER_SERVICE = 200


def _ref(version: AppVersion) -> VersionRef:
    return VersionRef(
        id=version.id,
        version=version.version,
        git_commit_hash=version.git_commit_hash,
        dsl_version=version.dsl_version,
    )


def _key_path(base: str, key: str) -> str:
    return f"{base}.{key}" if key.isidentifier() else f'{base}["{key}"]'


def dsl_changes(before: Any, after: Any, path: str = "$") -> list[DslChangeData]:
    """JSON 結構差異：物件依 key、陣列依索引；型別不同或純值不同都算 changed。"""
    changes: list[DslChangeData] = []
    if isinstance(before, dict) and isinstance(after, dict):
        for key in sorted(set(before) | set(after), key=str):
            child = _key_path(path, str(key))
            if key not in before:
                changes.append(DslChangeData(path=child, change="added", after=after[key]))
            elif key not in after:
                changes.append(DslChangeData(path=child, change="removed", before=before[key]))
            else:
                changes.extend(dsl_changes(before[key], after[key], child))
    elif isinstance(before, list) and isinstance(after, list):
        for index in range(max(len(before), len(after))):
            child = f"{path}[{index}]"
            if index >= len(before):
                changes.append(DslChangeData(path=child, change="added", after=after[index]))
            elif index >= len(after):
                changes.append(DslChangeData(path=child, change="removed", before=before[index]))
            else:
                changes.extend(dsl_changes(before[index], after[index], child))
    elif before != after or type(before) is not type(after):
        changes.append(DslChangeData(path=path, change="changed", before=before, after=after))
    return changes


def _digest(entry: Any) -> str | None:
    if isinstance(entry, dict):
        value = entry.get("image_digest")
        return value if isinstance(value, str) else None
    return entry if isinstance(entry, str) else None


async def _load(
    session: AsyncSession, access: ApplicationAccess, version_id: uuid.UUID, field: str
) -> AppVersion:
    version = await session.get(AppVersion, version_id)
    if version is None or version.application_id != access.application.id:
        raise AppError(
            422,
            ErrorCode.VALIDATION_ERROR,
            "找不到這個版本，或它不屬於這個應用",
            details=[{"field": field, "message": "找不到這個版本，或它不屬於這個應用"}],
        )
    return version


async def compare_versions(
    session: AsyncSession,
    access: ApplicationAccess,
    git: GitClient | None,
    from_id: uuid.UUID,
    to_id: uuid.UUID,
) -> VersionCompareData:
    old = await _load(session, access, from_id, "from")
    new = await _load(session, access, to_id, "to")
    repo = access.application.gitea_repo
    services: list[ServiceDiffData] = []
    for name in sorted(set(old.services or {}) | set(new.services or {})):
        before = (old.services or {}).get(name)
        after = (new.services or {}).get(name)
        status = (
            "added"
            if before is None
            else "removed"
            if after is None
            else "unchanged"
            if _digest(before) == _digest(after) and old.git_commit_hash == new.git_commit_hash
            else "changed"
        )
        files: list[FileDiffData] = []
        truncated = False
        if status != "unchanged" and old.git_commit_hash != new.git_commit_hash:
            if git is None or repo is None:
                raise AppError(
                    503, ErrorCode.GIT_NOT_CONFIGURED, "尚未設定 Gitea，無法比較程式碼差異"
                )
            try:
                diff = await diff_commits(
                    git,
                    repo,
                    old.git_commit_hash,
                    new.git_commit_hash,
                    prefix=name,
                    max_files=MAX_FILES_PER_SERVICE,
                )
            except GitError as exc:
                logger.warning("version_compare_git_failed", code=exc.code, service=name)
                raise AppError(
                    503, ErrorCode.SERVICE_UNAVAILABLE, "讀取應用 repo 失敗，請稍後重試"
                ) from None
            files = [
                FileDiffData(path=f.path, status=f.status, diff=f.diff, truncated=f.truncated)
                for f in diff.files
            ]
            truncated = diff.truncated
        services.append(
            ServiceDiffData(
                name=name,
                status=status,
                from_image_digest=_digest(before),
                to_image_digest=_digest(after),
                files=files,
                truncated=truncated,
            )
        )
    changes = dsl_changes(old.dsl, new.dsl)
    return VersionCompareData(
        from_version=_ref(old),
        to_version=_ref(new),
        services=services,
        dsl_changes=changes[:MAX_DSL_CHANGES],
        dsl_changes_truncated=len(changes) > MAX_DSL_CHANGES,
    )
