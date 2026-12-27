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
- 可見性：有 `applications.read` 看全部；否則要有 `projects.read`，且看得到所屬 Project
  （ADR-0010），或在這個應用有明確的應用角色指派（本人、本人部門、上層部門且含下層、本人的平台角色；
  不算 DSL 的預設角色）。兩個碼都沒有回 403，看不到回 404。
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

from sqlalchemy import ColumnElement, Select, and_, func, or_, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.api.deps import CurrentUser
from app.core.crypto import SecretCipher
from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import (
    Application,
    AppRepository,
    AppRoleAssignment,
    AppVersion,
    Department,
    Deployment,
    Project,
    ReleaseRequest,
    User,
)
from app.schemas.application import (
    ApplicationData,
    ApplicationEnvironments,
    AppVersionData,
    DeploymentData,
    DeploymentListItem,
    LatestReleaseData,
    ProductionEnvironmentData,
    ProductionLastDeployment,
    RepoProvisionData,
    TestEnvironmentData,
    TestLastDeployment,
)
from app.schemas.common import ErrorCode
from app.schemas.project import DepartmentRef, UserRef
from app.services.audit import AuditRecorder
from app.services.department_tree import department_ancestor_ids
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


async def accesses_for(
    session: AsyncSession, current: CurrentUser, rows: Sequence[tuple[Application, Project]]
) -> list[ApplicationAccess]:
    """批次算多個應用的管理權限（一次查全部 Project 的成員角色，避免 N+1）。"""
    if current.has("applications.manage"):
        return [ApplicationAccess(a, p, True) for a, p in rows]
    roles = await membership_roles(session, current.user.id, [p.id for _, p in rows])
    return [ApplicationAccess(a, p, roles.get(p.id) == OWNER) for a, p in rows]


async def assigned_application_ids(
    session: AsyncSession, current: CurrentUser
) -> Select[uuid.UUID]:
    """目前使用者有明確應用角色指派的應用 id（不算 DSL 的預設角色）。

    指派對象符合任一：本人、本人所屬部門、本人上層部門且指派含下層、本人持有的平台角色。
    """
    department_id = current.user.department_id
    ancestors = (await department_ancestor_ids(session, department_id)) - {department_id}
    conditions: list[ColumnElement[bool]] = [
        AppRoleAssignment.user_id == current.user.id,
        AppRoleAssignment.department_id == department_id,
    ]
    if ancestors:
        conditions.append(
            and_(
                AppRoleAssignment.department_id.in_(ancestors),
                AppRoleAssignment.include_descendants.is_(True),
            )
        )
    if current.roles:
        conditions.append(AppRoleAssignment.platform_role_code.in_(current.roles))
    return select(AppRoleAssignment.application_id).where(or_(*conditions))


def published_with_default_role() -> ColumnElement[bool]:
    """已發布、而且正式版本的 DSL 有 `default: true` 角色的應用（所有啟用中的使用者都有角色）。"""
    return Application.current_version_id.in_(
        select(AppVersion.id).where(AppVersion.dsl["roles"].contains([{"default": True}]))
    )


async def my_application_ids(session: AsyncSession, current: CurrentUser) -> ColumnElement[bool]:
    """「我的應用」（P5-e1 #139）：有明確的應用角色指派，或已發布且我有 DSL 的預設角色。"""
    return or_(
        Application.id.in_(await assigned_application_ids(session, current)),
        published_with_default_role(),
    )


async def application_visibility(
    session: AsyncSession, current: CurrentUser
) -> ColumnElement[bool] | None:
    """Application 的可見性條件；None 代表全部看得到（`applications.read`）。

    兩個權限碼都沒有回 403。其他人：看得到所屬 Project，或有應用角色指派。
    """
    if current.has("applications.read"):
        return None
    if not current.has("projects.read"):
        raise AppError(403, ErrorCode.FORBIDDEN, "沒有執行此操作的權限")
    scope = await build_scope(session, current)
    return or_(
        Application.project_id.in_(visible_projects(scope).with_only_columns(Project.id)),
        Application.id.in_(await assigned_application_ids(session, current)),
    )


async def visible_application(
    session: AsyncSession,
    current: CurrentUser,
    *,
    application_id: uuid.UUID | None = None,
    project_id: uuid.UUID | None = None,
) -> ApplicationAccess:
    """依 id 或所屬 Project 取得看得到的 Application；權限碼不足 403、看不到 404。"""
    visibility = await application_visibility(session, current)
    stmt = select(Application, Project).join(Project, Project.id == Application.project_id)
    if application_id is not None:
        stmt = stmt.where(Application.id == application_id)
    if project_id is not None:
        stmt = stmt.where(Application.project_id == project_id)
    if visibility is not None:
        stmt = stmt.where(visibility)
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


def _repo_data(repo: AppRepository | None) -> RepoProvisionData:
    if repo is None:
        return RepoProvisionData(
            status="pending",
            attempts=0,
            last_error_code=None,
            last_error=None,
            last_attempt_at=None,
            provisioned_at=None,
        )
    return RepoProvisionData(
        status=repo.status,
        attempts=repo.attempts,
        last_error_code=repo.last_error_code,
        last_error=repo.last_error,
        last_attempt_at=repo.last_attempt_at,
        provisioned_at=repo.provisioned_at,
    )


async def _latest_deployments(
    session: AsyncSession, application_ids: Sequence[uuid.UUID], environment: str
) -> dict[uuid.UUID, Deployment]:
    """每個應用在指定環境最新一筆部署（只載入顯示要用的欄位，不載入 plan／log）。"""
    rows = await session.scalars(
        select(Deployment)
        .options(
            load_only(
                Deployment.id,
                Deployment.application_id,
                Deployment.status,
                Deployment.triggered_by,
                Deployment.completed_at,
            )
        )
        .where(
            Deployment.application_id.in_(application_ids), Deployment.environment == environment
        )
        .order_by(Deployment.application_id, Deployment.created_at.desc(), Deployment.id)
        .ext(distinct_on(Deployment.application_id))
    )
    return {row.application_id: row for row in rows}


def _status_of(deployment: Deployment | None) -> str | None:
    return deployment.status if deployment is not None else None


def _environments(
    application: Application,
    versions: dict[uuid.UUID, int],
    test: Deployment | None,
    production: Deployment | None,
) -> ApplicationEnvironments:
    """`environments`：各環境目前版本與最新部署；沒有版本（還沒部署、還沒發布）的環境為 None。"""
    test_data: TestEnvironmentData | None = None
    if application.test_version_id is not None:
        test_data = TestEnvironmentData(
            version_id=application.test_version_id,
            version=versions[application.test_version_id],
            last_deployment=(
                TestLastDeployment(id=test.id, status=test.status, completed_at=test.completed_at)
                if test is not None
                else None
            ),
        )
    production_data: ProductionEnvironmentData | None = None
    if application.current_version_id is not None:
        production_data = ProductionEnvironmentData(
            version_id=application.current_version_id,
            version=versions[application.current_version_id],
            published_at=application.published_at,
            last_deployment=(
                ProductionLastDeployment(
                    id=production.id,
                    status=production.status,
                    triggered_by=production.triggered_by,
                    completed_at=production.completed_at,
                )
                if production is not None
                else None
            ),
        )
    return ApplicationEnvironments(test=test_data, production=production_data)


async def serialize_applications(
    session: AsyncSession, accesses: Sequence[ApplicationAccess]
) -> list[ApplicationData]:
    """批次序列化（負責人、部門、repo、版本號、最新測試部署各查一次）。"""
    if not accesses:
        return []
    applications = [access.application for access in accesses]
    ids = [application.id for application in applications]
    owners = await _users(session, {application.owner_id for application in applications})
    department_ids = {application.department_id for application in applications}
    departments = {
        row.id: row
        for row in await session.scalars(
            select(Department).where(Department.id.in_(department_ids))
        )
    }
    repos = {
        row.application_id: row
        for row in await session.scalars(
            select(AppRepository).where(AppRepository.application_id.in_(ids))
        )
    }
    latest_versions = {
        application_id: version
        for application_id, version in await session.execute(
            select(AppVersion.application_id, func.max(AppVersion.version))
            .where(AppVersion.application_id.in_(ids))
            .group_by(AppVersion.application_id)
        )
    }
    pointer_ids = {
        version_id
        for a in applications
        for version_id in (a.test_version_id, a.current_version_id)
        if version_id is not None
    }
    pointer_versions: dict[uuid.UUID, int] = {}
    if pointer_ids:
        pointer_versions = {
            version_id: version
            for version_id, version in await session.execute(
                select(AppVersion.id, AppVersion.version).where(AppVersion.id.in_(pointer_ids))
            )
        }
    # 每個應用兩個環境最新一筆部署（created_at 新到舊，同時間用 id 決定）
    latest_test = await _latest_deployments(session, ids, "test")
    latest_production = await _latest_deployments(session, ids, "production")
    production_deployed_at = {
        application_id: completed_at
        for application_id, completed_at in await session.execute(
            select(Deployment.application_id, func.max(Deployment.completed_at))
            .where(
                Deployment.application_id.in_(ids),
                Deployment.environment == "production",
                Deployment.status == "succeeded",
            )
            .group_by(Deployment.application_id)
        )
    }
    items: list[ApplicationData] = []
    for access in accesses:
        application = access.application
        owner = owners[application.owner_id]  # FK RESTRICT 保證存在
        department = departments[application.department_id]
        items.append(
            ApplicationData(
                id=application.id,
                project_id=application.project_id,
                code=application.code,
                name=application.name,
                status=application.status,
                owner=UserRef(id=owner.id, employee_no=owner.employee_no, username=owner.username),
                department=DepartmentRef(
                    id=department.id, code=department.code, name=department.name
                ),
                test_version_id=application.test_version_id,
                test_version=(
                    pointer_versions.get(application.test_version_id)
                    if application.test_version_id
                    else None
                ),
                latest_version=latest_versions.get(application.id),
                test_environment_status=_status_of(latest_test.get(application.id)),
                current_version_id=application.current_version_id,
                current_version=(
                    pointer_versions.get(application.current_version_id)
                    if application.current_version_id
                    else None
                ),
                published_at=application.published_at,
                production_environment_status=_status_of(latest_production.get(application.id)),
                production_deployed_at=production_deployed_at.get(application.id),
                environments=_environments(
                    application,
                    pointer_versions,
                    latest_test.get(application.id),
                    latest_production.get(application.id),
                ),
                gitea_repo=application.gitea_repo,
                repo=_repo_data(repos.get(application.id)),
                can_manage=access.can_manage,
                created_at=application.created_at,
                updated_at=application.updated_at,
            )
        )
    return items


async def serialize_application(
    session: AsyncSession, access: ApplicationAccess
) -> ApplicationData:
    return (await serialize_applications(session, [access]))[0]


async def serialize_versions(
    session: AsyncSession, versions: Sequence[AppVersion]
) -> list[AppVersionData]:
    users = await _users(session, {version.created_by for version in versions})
    releases = await _latest_releases(session, [version.id for version in versions])
    pointers = await _environment_pointers(
        session, {version.application_id for version in versions}
    )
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
            scan_status=version.scan_status,
            qa_status=version.qa_status,
            change_class=version.change_class,
            latest_release=releases.get(version.id),
            environments=[
                environment
                for environment, version_id in zip(
                    ("test", "production"),
                    pointers.get(version.application_id, (None, None)),
                    strict=True,
                )
                if version_id == version.id
            ],
            created_at=version.created_at,
        )
        for version in versions
    ]


async def _latest_releases(
    session: AsyncSession, version_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, LatestReleaseData]:
    """每個版本最近一筆發布申請（P5-f #78）。"""
    if not version_ids:
        return {}
    rows = await session.scalars(
        select(ReleaseRequest)
        .options(
            load_only(
                ReleaseRequest.id,
                ReleaseRequest.app_version_id,
                ReleaseRequest.status,
                ReleaseRequest.change_class,
                ReleaseRequest.decided_at,
            )
        )
        .where(ReleaseRequest.app_version_id.in_(version_ids))
        .order_by(
            ReleaseRequest.app_version_id, ReleaseRequest.created_at.desc(), ReleaseRequest.id
        )
        .ext(distinct_on(ReleaseRequest.app_version_id))
    )
    return {
        row.app_version_id: LatestReleaseData(
            id=row.id, status=row.status, change_class=row.change_class, decided_at=row.decided_at
        )
        for row in rows
    }


async def _environment_pointers(
    session: AsyncSession, application_ids: set[uuid.UUID]
) -> dict[uuid.UUID, tuple[uuid.UUID | None, uuid.UUID | None]]:
    """應用 id → (測試版本 id, 正式版本 id)。"""
    if not application_ids:
        return {}
    rows = await session.execute(
        select(Application.id, Application.test_version_id, Application.current_version_id).where(
            Application.id.in_(application_ids)
        )
    )
    return {application_id: (test_id, current_id) for application_id, test_id, current_id in rows}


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
            triggered_by=deployment.triggered_by,
            rollback_from=deployment.rollback_from,
            rollback_reason=deployment.rollback_reason,
            backup_path=deployment.backup_path,
            started_at=deployment.started_at,
            completed_at=deployment.completed_at,
            created_at=deployment.created_at,
        )
        for deployment, version in rows
    ]


async def serialize_deployment_items(
    session: AsyncSession,
    rows: Sequence[tuple[Deployment, int, int | None, str, str]],
) -> list[DeploymentListItem]:
    """部署管理中心的列：(部署, 版本號, 回復來源的版本號, 應用代碼, 應用名稱)。"""
    users = await _users(session, {deployment.deployed_by for deployment, *_ in rows})
    return [
        DeploymentListItem(
            id=deployment.id,
            application_id=deployment.application_id,
            application_code=code,
            application_name=name,
            app_version_id=deployment.app_version_id,
            version=version,
            environment=deployment.environment,
            status=deployment.status,
            deployed_by=_user_ref(
                users.get(deployment.deployed_by) if deployment.deployed_by else None
            ),
            triggered_by=deployment.triggered_by,
            rollback_from=deployment.rollback_from,
            rollback_from_version=rollback_version,
            rollback_reason=deployment.rollback_reason,
            release_request_id=deployment.release_request_id,
            backup_path=deployment.backup_path,
            started_at=deployment.started_at,
            completed_at=deployment.completed_at,
            created_at=deployment.created_at,
        )
        for deployment, version, rollback_version, code, name in rows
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
