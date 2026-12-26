"""Application 的建立、可見性、序列化，以及應用 repo 的建立（P4-a #47）。

- 建立 Project 時同一個交易建立 Application 與一筆 `pending` 的 `app_repositories`
  （`create_application_for_project`），commit 之後才呼叫 Gitea（`provision_with_audit`）：
  Gitea 失敗不會讓 Project 建立失敗，只把 repo 狀態記成 `failed`，之後用
  `POST /applications/{id}/repo/provision` 重試。
- 應用代碼（`code`）：Project 名稱轉 slug（小寫英數，其他字元變 `_`；沒有英數字時用 `app`；
  不是英文字母開頭時前面加 `app_`），截到 33 字，再加 `_` 與 Project id 前 6 碼；
  已被使用時把 id 加長到 8、10…碼。符合 Application DSL 的 AppCode
  （`^[a-z][a-z0-9_]*$`，2～40 字），
  同時是 Gitea repo 名稱與之後的應用 schema 名稱（`app_<code>_test`）。
- 可見性：有 `applications.read` 看全部；否則要有 `projects.read` 且看得到所屬 Project（ADR-0010）。
  兩個碼都沒有回 403，看不到回 404。
- 管理（重建 repo）：Project 的 owner 成員，或有 `applications.manage`。
- Agent token 用 `SecretCipher` 加密後存在 `app_repositories.token_ciphertext`，只有
  `load_repo_token`（給 worker）會解密；不寫進日誌、稽核或任何 API 回應。
"""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser
from app.core.crypto import SecretCipher
from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import (
    Application,
    AppRepository,
    AppVersion,
    Department,
    Deployment,
    Project,
    User,
)
from app.schemas.application import (
    ApplicationData,
    AppVersionData,
    DeploymentData,
    RepoProvisionData,
)
from app.schemas.common import ErrorCode
from app.schemas.project import DepartmentRef, UserRef
from app.services.audit import AuditRecorder
from app.services.project_scope import OWNER, build_scope, membership_roles, visible_projects
from jb_one_git import GitClient, GiteaSettings, GitError

logger = get_logger(__name__)

CODE_MAX_LENGTH = 40
_SUFFIX_HEX = 6
_NOT_FOUND = "找不到這個應用"
NOT_CONFIGURED_CODE = "GIT_NOT_CONFIGURED"
_NOT_CONFIGURED_MESSAGE = "尚未設定 Gitea（GITEA_URL、GITEA_ADMIN_TOKEN），應用 repo 還沒建立"

READY = "ready"
FAILED = "failed"


# ---- 應用代碼 ----


def slugify(name: str) -> str:
    """名稱轉成代碼的前段（migration 0009 的 `_slug` 是同一套規則）。"""
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    if not slug:
        return "app"
    if not slug[0].isalpha():
        slug = f"app_{slug}"
    return slug[: CODE_MAX_LENGTH - _SUFFIX_HEX - 1].rstrip("_")


def code_candidates(name: str, project_id: uuid.UUID) -> Iterator[str]:
    base = slugify(name)
    hex_id = project_id.hex
    for length in range(_SUFFIX_HEX, len(hex_id) + 1, 2):
        yield f"{base[: CODE_MAX_LENGTH - length - 1].rstrip('_')}_{hex_id[:length]}"
    while True:  # 32 碼都撞到（實務上不會發生）就用隨機值
        yield f"app_{uuid.uuid4().hex[:12]}"


async def allocate_code(session: AsyncSession, name: str, project_id: uuid.UUID) -> str:
    for candidate in code_candidates(name, project_id):
        taken = await session.scalar(select(Application.id).where(Application.code == candidate))
        if taken is None:
            return candidate
    raise AssertionError("unreachable")  # pragma: no cover


async def create_application_for_project(session: AsyncSession, project: Project) -> Application:
    """在目前的交易裡為 Project 建立 Application 與 `pending` 的應用 repo 紀錄（不呼叫 Gitea）。"""
    application = Application(
        project_id=project.id,
        code=await allocate_code(session, project.name, project.id),
        name=project.name,
        owner_id=project.owner_id,
        department_id=project.department_id,
    )
    session.add(application)
    await session.flush()
    session.add(AppRepository(application_id=application.id))
    await session.flush()
    return application


# ---- 可見性與權限 ----


@dataclass(frozen=True)
class ApplicationAccess:
    application: Application
    project: Project
    can_manage: bool


def _not_found() -> AppError:
    return AppError(404, ErrorCode.NOT_FOUND, _NOT_FOUND)


async def _access(
    session: AsyncSession, current: CurrentUser, application: Application, project: Project
) -> ApplicationAccess:
    can_manage = current.has("applications.manage")
    if not can_manage:
        role = (await membership_roles(session, current.user.id, [project.id])).get(project.id)
        can_manage = role == OWNER
    return ApplicationAccess(application, project, can_manage)


async def visible_application(
    session: AsyncSession,
    current: CurrentUser,
    *,
    application_id: uuid.UUID | None = None,
    project_id: uuid.UUID | None = None,
) -> ApplicationAccess:
    """依 id 或所屬 Project 取得看得到的 Application；權限碼不足 403、看不到 404。"""
    sees_all = current.has("applications.read")
    if not sees_all and not current.has("projects.read"):
        raise AppError(403, ErrorCode.FORBIDDEN, "沒有執行此操作的權限")
    stmt = select(Application, Project).join(Project, Project.id == Application.project_id)
    if application_id is not None:
        stmt = stmt.where(Application.id == application_id)
    if project_id is not None:
        stmt = stmt.where(Application.project_id == project_id)
    if not sees_all:
        scope = await build_scope(session, current)
        stmt = stmt.where(Project.id.in_(visible_projects(scope).with_only_columns(Project.id)))
    row = (await session.execute(stmt)).first()
    if row is None:
        raise _not_found()
    application, project = row
    return await _access(session, current, application, project)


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


async def serialize_application(
    session: AsyncSession, access: ApplicationAccess
) -> ApplicationData:
    application = access.application
    owner = await session.get(User, application.owner_id)
    department = await session.get(Department, application.department_id)
    repo = await session.scalar(
        select(AppRepository).where(AppRepository.application_id == application.id)
    )
    assert owner is not None and department is not None  # noqa: S101 - FK RESTRICT 保證存在
    repo_data = (
        RepoProvisionData(
            status=repo.status,
            attempts=repo.attempts,
            last_error_code=repo.last_error_code,
            last_error=repo.last_error,
            last_attempt_at=repo.last_attempt_at,
            provisioned_at=repo.provisioned_at,
        )
        if repo is not None
        else RepoProvisionData(
            status="pending",
            attempts=0,
            last_error_code=None,
            last_error=None,
            last_attempt_at=None,
            provisioned_at=None,
        )
    )
    return ApplicationData(
        id=application.id,
        project_id=application.project_id,
        code=application.code,
        name=application.name,
        status=application.status,
        owner=UserRef(id=owner.id, employee_no=owner.employee_no, username=owner.username),
        department=DepartmentRef(id=department.id, code=department.code, name=department.name),
        test_version_id=application.test_version_id,
        current_version_id=application.current_version_id,
        gitea_repo=application.gitea_repo,
        repo=repo_data,
        can_manage=access.can_manage,
        created_at=application.created_at,
        updated_at=application.updated_at,
    )


async def serialize_versions(
    session: AsyncSession, versions: Sequence[AppVersion]
) -> list[AppVersionData]:
    users = await _users(session, {version.created_by for version in versions})
    return [
        AppVersionData(
            id=version.id,
            version=version.version,
            dsl_version=version.dsl_version,
            status=version.status,
            change_summary=version.change_summary,
            source_task_id=version.source_task_id,
            source_specification_id=version.source_specification_id,
            created_by=_user_ref(users.get(version.created_by) if version.created_by else None),
            services=version.services,
            git_commit_hash=version.git_commit_hash,
            created_at=version.created_at,
        )
        for version in versions
    ]


async def serialize_deployments(
    session: AsyncSession, rows: Sequence[tuple[Deployment, int]]
) -> list[DeploymentData]:
    users = await _users(session, {deployment.deployed_by for deployment, _ in rows})
    return [
        DeploymentData(
            id=deployment.id,
            app_version_id=deployment.app_version_id,
            version=version,
            environment=deployment.environment,
            status=deployment.status,
            deployed_by=_user_ref(
                users.get(deployment.deployed_by) if deployment.deployed_by else None
            ),
            rollback_from=deployment.rollback_from,
            started_at=deployment.started_at,
            completed_at=deployment.completed_at,
            created_at=deployment.created_at,
        )
        for deployment, version in rows
    ]


# ---- 應用 repo ----


@dataclass(frozen=True)
class ProvisionResult:
    ok: bool
    attempt: int
    repo: str | None = None
    already_ready: bool = False
    step: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    agent_username: str | None = None
    token_name: str | None = None
    token_scopes: tuple[str, ...] = ()
    required_status_contexts: tuple[str, ...] = ()


async def provision_repository(
    session: AsyncSession,
    application_id: uuid.UUID,
    *,
    git: GitClient | None,
    cipher: SecretCipher,
    settings: GiteaSettings,
) -> ProvisionResult:
    """建立應用 repo、main 分支保護、限定 repo 的 Agent token（每一步都冪等，可重試）。

    鎖住 `app_repositories` 那一列直到結果寫入，同一個應用同時重試會排隊。結果一律 commit。
    """
    # session 是 expire_on_commit=False：鎖到之後要重新讀值（populate_existing），
    # 不然會拿到同一個 session 先前載入的舊狀態，兩個重試同時進來時第二個會重做一次。
    repo_row = await session.scalar(
        select(AppRepository)
        .where(AppRepository.application_id == application_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    application = await session.get(Application, application_id, populate_existing=True)
    if application is None:
        raise _not_found()
    if repo_row is None:  # 理論上不會發生（建立 Application 時一起建立）
        repo_row = AppRepository(application_id=application_id)
        session.add(repo_row)
        await session.flush()
    if repo_row.status == READY and application.gitea_repo:
        await session.commit()
        return ProvisionResult(
            ok=True, attempt=repo_row.attempts, repo=application.gitea_repo, already_ready=True
        )

    now = datetime.now(UTC)
    if git is None:
        repo_row.status = FAILED
        repo_row.last_error_code = NOT_CONFIGURED_CODE
        repo_row.last_error = _NOT_CONFIGURED_MESSAGE
        repo_row.last_attempt_at = now
        await session.commit()
        return ProvisionResult(
            ok=False,
            attempt=repo_row.attempts,
            step="configuration",
            error_code=NOT_CONFIGURED_CODE,
            error_message=_NOT_CONFIGURED_MESSAGE,
        )

    repo_row.attempts += 1
    repo_row.last_attempt_at = now
    attempt = repo_row.attempts
    contexts = (settings.gitea_required_status_context,)
    step = "create_repo"
    try:
        async with asyncio.timeout(settings.gitea_provision_timeout_seconds):
            info = await git.create_repo(application.code, description=application.name)
            step = "protect_branch"
            await git.protect_branch(
                info.full_name, info.default_branch, required_status_contexts=contexts
            )
            step = "create_repo_token"
            token = await git.create_repo_token(info.full_name)
    except GitError as exc:
        error_code, error_message = exc.code, exc.message
    except TimeoutError:
        error_code = "GIT_UNAVAILABLE"
        error_message = (
            f"建立應用 repo 超過 {settings.gitea_provision_timeout_seconds:g} 秒，請稍後重試"
        )
    except Exception as exc:  # 最後防線：任何意外都不能讓 Project 建立變成 500
        # 不把例外訊息寫進 last_error（可能夾帶 URL 等內部資訊），只記類別
        logger.exception("app_repo_provision_unexpected_error", application_id=str(application_id))
        error_code = "GIT_UNAVAILABLE"
        error_message = f"建立應用 repo 時發生未預期的錯誤（{type(exc).__name__}），請稍後重試"
    else:
        repo_row.status = READY
        repo_row.last_error_code = None
        repo_row.last_error = None
        repo_row.provisioned_at = now
        repo_row.agent_username = token.username
        repo_row.token_name = token.name
        repo_row.token_ciphertext = cipher.encrypt(token.token)
        repo_row.token_created_at = now
        application.gitea_repo = info.full_name
        await session.commit()
        logger.info(
            "app_repo_provisioned",
            application_id=str(application_id),
            repo=info.full_name,
            agent_username=token.username,
            attempt=attempt,
        )
        return ProvisionResult(
            ok=True,
            attempt=attempt,
            repo=info.full_name,
            agent_username=token.username,
            token_name=token.name,
            token_scopes=token.scopes,
            required_status_contexts=contexts,
        )

    repo_row.status = FAILED
    repo_row.last_error_code = error_code
    repo_row.last_error = error_message
    await session.commit()
    logger.warning(
        "app_repo_provision_failed",
        application_id=str(application_id),
        step=step,
        error_code=error_code,
        attempt=attempt,
    )
    return ProvisionResult(
        ok=False, attempt=attempt, step=step, error_code=error_code, error_message=error_message
    )


async def provision_with_audit(
    session: AsyncSession,
    audit: AuditRecorder,
    application_id: uuid.UUID,
    *,
    git: GitClient | None,
    cipher: SecretCipher,
    settings: GiteaSettings,
) -> ProvisionResult:
    """`provision_repository` 加上稽核：成功記 repo 建立與 token 產生，失敗記原因。

    稽核內容都不含 token。
    """
    result = await provision_repository(
        session, application_id, git=git, cipher=cipher, settings=settings
    )
    if result.already_ready:
        return result
    if result.ok:
        await audit.record(
            "application.repo.create",
            "application",
            application_id,
            {
                "repo": result.repo,
                "protected_branch": "main",
                "required_status_contexts": list(result.required_status_contexts),
                "attempt": result.attempt,
            },
        )
        await audit.record(
            "application.repo.token_create",
            "application",
            application_id,
            {
                "repo": result.repo,
                "agent_username": result.agent_username,
                "credential_name": result.token_name,
                "scopes": list(result.token_scopes),
            },
        )
    else:
        await audit.record(
            "application.repo.provision_failed",
            "application",
            application_id,
            {
                "step": result.step,
                "error_code": result.error_code,
                "message": result.error_message,
                "attempt": result.attempt,
            },
        )
    return result


async def load_repo_token(
    session: AsyncSession, cipher: SecretCipher, application_id: uuid.UUID
) -> str | None:
    """解密應用 repo 的 Agent token；**只給 worker 用**（API 不可回傳、不可寫日誌）。"""
    ciphertext = await session.scalar(
        select(AppRepository.token_ciphertext).where(AppRepository.application_id == application_id)
    )
    return cipher.decrypt(ciphertext) if ciphertext else None
