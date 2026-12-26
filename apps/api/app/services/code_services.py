"""程式碼服務與建置：可見性、序列化、觸發建置、日誌與 diff、由 manifest 同步服務清單（P4-c #51）。

- 可見性沿用 Application（`visible_application`）：Project 成員看得到自己專案的服務與建置，
  `applications.read` 看全部；看不到回 404，兩個權限碼都沒有回 403。
- 觸發與重試：`ApplicationAccess.can_manage`（Project owner 或 `applications.manage`）。
- 這裡只建 `queued` 的建置紀錄；排進 sandbox 佇列與執行在 `jb_one_worker.builds`。
- diff：有 PR 用 `GitClient.get_diff`；沒有 PR 時比較分支 commit 與 main 目前內容
  （只用 `get_tree`／`read_file`，Gitea API 沒有直接回文字 diff 的 compare 端點）。
"""

from __future__ import annotations

import difflib
import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser
from app.core.build_settings import BuildLogSettings
from app.core.errors import AppError
from app.models import CodeService, CodeServiceBuild, User
from app.schemas.code_service import (
    BuildCheckData,
    BuildData,
    BuildDiffData,
    BuildLogData,
    BuildSummaryData,
    CodeServiceData,
)
from app.schemas.common import ErrorCode
from app.schemas.project import UserRef
from app.services.applications import ApplicationAccess, visible_application
from app.services.code_service_builds import failed_check_names, resolve_log_path
from jb_one_codegen import MANIFEST_FILENAME, validate_manifest
from jb_one_git import GitClient, GitError, GitNotFoundError

_SERVICE_NOT_FOUND = "找不到這個程式碼服務"
_BUILD_NOT_FOUND = "找不到這個建置"
DIFF_MAX_BYTES = 2 * 1024 * 1024
DIFF_MAX_FILES = 300


@dataclass(frozen=True)
class ServiceAccess:
    service: CodeService
    access: ApplicationAccess


@dataclass(frozen=True)
class BuildAccess:
    build: CodeServiceBuild
    service: CodeService
    access: ApplicationAccess


def _not_found(message: str) -> AppError:
    return AppError(404, ErrorCode.NOT_FOUND, message)


async def visible_service(
    session: AsyncSession, current: CurrentUser, service_id: uuid.UUID
) -> ServiceAccess:
    service = await session.get(CodeService, service_id)
    if service is None:
        # 權限碼不足仍回 403（與 Application 一致），其餘一律 404，不透露服務是否存在
        if not (current.has("applications.read") or current.has("projects.read")):
            raise AppError(403, ErrorCode.FORBIDDEN, "沒有執行此操作的權限")
        raise _not_found(_SERVICE_NOT_FOUND)
    try:
        access = await visible_application(session, current, application_id=service.application_id)
    except AppError as exc:
        if exc.status_code == 404:
            raise _not_found(_SERVICE_NOT_FOUND) from None
        raise
    return ServiceAccess(service, access)


async def visible_build(
    session: AsyncSession, current: CurrentUser, build_id: uuid.UUID
) -> BuildAccess:
    build = await session.get(CodeServiceBuild, build_id)
    if build is None:
        if not (current.has("applications.read") or current.has("projects.read")):
            raise AppError(403, ErrorCode.FORBIDDEN, "沒有執行此操作的權限")
        raise _not_found(_BUILD_NOT_FOUND)
    try:
        found = await visible_service(session, current, build.service_id)
    except AppError as exc:
        if exc.status_code == 404:
            raise _not_found(_BUILD_NOT_FOUND) from None
        raise
    return BuildAccess(build, found.service, found.access)


# ---- 序列化 ----


async def _users(session: AsyncSession, ids: set[uuid.UUID | None]) -> dict[uuid.UUID, User]:
    wanted = {user_id for user_id in ids if user_id is not None}
    if not wanted:
        return {}
    return {row.id: row for row in await session.scalars(select(User).where(User.id.in_(wanted)))}


def _user_ref(user: User | None) -> UserRef | None:
    if user is None:
        return None
    return UserRef(id=user.id, employee_no=user.employee_no, username=user.username)


def _summary(build: CodeServiceBuild, users: dict[uuid.UUID, User]) -> BuildSummaryData:
    return BuildSummaryData(
        id=build.id,
        service_id=build.service_id,
        trigger=build.trigger,
        git_branch=build.git_branch,
        git_commit=build.git_commit,
        pr_number=build.pr_number,
        status=build.status,
        attempt=build.attempt,
        image_digest=build.image_digest,
        duration_ms=build.duration_ms,
        error_code=build.error_code,
        error_message=build.error_message,
        failed_checks=failed_check_names(build.checks),
        task_id=build.task_id,
        retry_of=build.retry_of,
        triggered_by=_user_ref(users.get(build.triggered_by) if build.triggered_by else None),
        created_at=build.created_at,
        started_at=build.started_at,
        finished_at=build.finished_at,
    )


async def serialize_builds(
    session: AsyncSession, builds: Sequence[CodeServiceBuild]
) -> list[BuildSummaryData]:
    users = await _users(session, {build.triggered_by for build in builds})
    return [_summary(build, users) for build in builds]


async def serialize_build(
    session: AsyncSession, found: BuildAccess, settings: BuildLogSettings
) -> BuildData:
    build = found.build
    (summary,) = await serialize_builds(session, [build])
    path = resolve_log_path(settings.build_log_root, build.log_path) if build.log_path else None
    return BuildData(
        **summary.model_dump(),
        service_name=found.service.name,
        application_id=found.service.application_id,
        checks=[BuildCheckData.model_validate(check) for check in build.checks],
        has_log=path is not None and path.is_file(),
        can_manage=found.access.can_manage,
    )


async def serialize_services(
    session: AsyncSession, services: Sequence[CodeService], access: ApplicationAccess
) -> list[CodeServiceData]:
    build_ids = [s.current_build_id for s in services if s.current_build_id is not None]
    builds: dict[uuid.UUID, BuildSummaryData] = {}
    if build_ids:
        rows = (
            await session.scalars(
                select(CodeServiceBuild).where(CodeServiceBuild.id.in_(build_ids))
            )
        ).all()
        builds = {item.id: item for item in await serialize_builds(session, rows)}
    return [
        CodeServiceData(
            id=service.id,
            application_id=service.application_id,
            name=service.name,
            kind=service.kind,
            purpose=service.purpose,
            status=service.status,
            current_build=builds.get(service.current_build_id)
            if service.current_build_id
            else None,
            can_manage=access.can_manage,
            created_at=service.created_at,
            updated_at=service.updated_at,
        )
        for service in services
    ]


# ---- 建立 ----


async def create_build(
    session: AsyncSession,
    service: CodeService,
    *,
    trigger: str,
    branch: str,
    commit: str,
    pr_number: int | None = None,
    task_id: uuid.UUID | None = None,
    triggered_by: uuid.UUID | None = None,
    attempt: int = 1,
    retry_of: uuid.UUID | None = None,
) -> CodeServiceBuild:
    """在目前的交易裡建一筆 `queued` 的建置，並設成服務的 `current_build`。

    呼叫端 commit 後再排入 sandbox 佇列。

    P4-f 的 Agent 開 PR 後也呼叫這個（trigger=agent、帶 pr_number 與 task_id）。
    """
    build = CodeServiceBuild(
        service_id=service.id,
        trigger=trigger,
        git_branch=branch,
        git_commit=commit,
        pr_number=pr_number,
        task_id=task_id,
        triggered_by=triggered_by,
        attempt=attempt,
        retry_of=retry_of,
        status="queued",
        checks=[],
    )
    session.add(build)
    await session.flush()
    service.current_build_id = build.id
    await session.flush()
    return build


async def upsert_service(
    session: AsyncSession, application_id: uuid.UUID, name: str, kind: str, purpose: str | None
) -> tuple[CodeService, bool]:
    """依（應用, 名稱）新增或更新服務；回傳（服務, 是否新建）。"""
    service = await session.scalar(
        select(CodeService).where(
            CodeService.application_id == application_id, CodeService.name == name
        )
    )
    if service is None:
        service = CodeService(application_id=application_id, name=name, kind=kind, purpose=purpose)
        session.add(service)
        await session.flush()
        return service, True
    service.kind = kind
    if purpose is not None:
        service.purpose = purpose
    if service.status == "archived":
        service.status = "active"
    await session.flush()
    return service, False


async def sync_services_from_manifest(
    session: AsyncSession, git: GitClient, repo: str, application_id: uuid.UUID, branch: str
) -> list[str]:
    """讀分支上的 `jb-one.manifest.json`，把裡面的服務寫進 `code_services`；回傳新建的服務名稱。

    manifest 沒列到的既有服務不動（不自動封存）。manifest 不存在或不合格回 422。
    """
    try:
        text = await git.read_file(repo, MANIFEST_FILENAME, branch)
    except GitNotFoundError:
        raise AppError(
            422, ErrorCode.VALIDATION_ERROR, f"分支 {branch} 找不到 {MANIFEST_FILENAME}"
        ) from None
    except GitError as exc:
        raise AppError(503, ErrorCode.SERVICE_UNAVAILABLE, exc.message) from None
    try:
        manifest = json.loads(text)
    except ValueError:
        raise AppError(422, ErrorCode.VALIDATION_ERROR, f"{MANIFEST_FILENAME} 不是 JSON") from None
    issues = validate_manifest(manifest)
    if issues:
        raise AppError(
            422,
            ErrorCode.VALIDATION_ERROR,
            f"{MANIFEST_FILENAME} 不合格",
            details=[{"path": issue.path, "message": issue.message} for issue in issues],
        )
    created: list[str] = []
    for entry in manifest["services"]:
        _, is_new = await upsert_service(
            session, application_id, entry["name"], entry["kind"], entry.get("purpose")
        )
        if is_new:
            created.append(entry["name"])
    return created


# ---- 日誌與 diff ----


def read_build_log(build: CodeServiceBuild, settings: BuildLogSettings) -> BuildLogData:
    path = resolve_log_path(settings.build_log_root, build.log_path) if build.log_path else None
    if path is None or not path.is_file():
        return BuildLogData(build_id=build.id, available=False, content="", size=0, truncated=False)
    size = path.stat().st_size
    limit = settings.build_log_tail_bytes
    with path.open("rb") as handle:
        if size > limit:
            handle.seek(size - limit)
        data = handle.read(limit)
    content = data.decode("utf-8", errors="replace")
    if size > limit:
        content = content.split("\n", 1)[-1]  # 從下一個完整行開始
    return BuildLogData(
        build_id=build.id, available=True, content=content, size=size, truncated=size > limit
    )


def _truncate(diff: str) -> tuple[str, bool]:
    data = diff.encode("utf-8")
    if len(data) <= DIFF_MAX_BYTES:
        return diff, False
    return data[:DIFF_MAX_BYTES].decode("utf-8", errors="ignore"), True


async def _branch_diff(git: GitClient, repo: str, base: str, head: str) -> tuple[str, int, bool]:
    base_tree = {e.path: e.sha for e in await git.get_tree(repo, base) if e.type == "blob"}
    head_tree = {e.path: e.sha for e in await git.get_tree(repo, head) if e.type == "blob"}
    changed = sorted(
        p for p in set(base_tree) | set(head_tree) if base_tree.get(p) != head_tree.get(p)
    )
    truncated = len(changed) > DIFF_MAX_FILES
    chunks: list[str] = []
    size = 0
    for path in changed[:DIFF_MAX_FILES]:
        try:
            old = await git.read_file(repo, path, base) if path in base_tree else ""
            new = await git.read_file(repo, path, head) if path in head_tree else ""
        except UnicodeDecodeError:
            chunks.append(f"Binary files a/{path} and b/{path} differ\n")
            continue
        chunk = "".join(
            difflib.unified_diff(
                old.splitlines(keepends=True),
                new.splitlines(keepends=True),
                fromfile=f"a/{path}" if path in base_tree else "/dev/null",
                tofile=f"b/{path}" if path in head_tree else "/dev/null",
            )
        )
        if chunk and not chunk.endswith("\n"):
            chunk += "\n"
        chunks.append(chunk)
        size += len(chunk)
        if size > DIFF_MAX_BYTES:
            truncated = True
            break
    return "".join(chunks), len(changed), truncated


def _files_in_diff(diff: str) -> int:
    return sum(1 for line in diff.splitlines() if line.startswith("+++ "))


async def build_diff(git: GitClient, repo: str, build: CodeServiceBuild) -> BuildDiffData:
    """PR 的 diff，或分支 commit 對 main 的差異。Gitea 錯誤：找不到 404、其他 503。"""
    try:
        if build.pr_number is not None:
            raw = await git.get_diff(repo, build.pr_number)
            diff, truncated = _truncate(raw)
            return BuildDiffData(
                build_id=build.id,
                source="pull_request",
                pr_number=build.pr_number,
                base="main",
                head=build.git_branch,
                files_changed=_files_in_diff(raw),
                diff=diff,
                truncated=truncated,
            )
        diff, files_changed, truncated = await _branch_diff(git, repo, "main", build.git_commit)
    except GitNotFoundError as exc:
        raise _not_found(f"Gitea 找不到要比較的內容：{exc.message}") from None
    except GitError as exc:
        raise AppError(503, ErrorCode.SERVICE_UNAVAILABLE, exc.message) from None
    diff, cut = _truncate(diff)
    return BuildDiffData(
        build_id=build.id,
        source="branch",
        pr_number=None,
        base="main",
        head=build.git_commit,
        files_changed=files_changed,
        diff=diff,
        truncated=truncated or cut,
    )
