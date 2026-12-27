"""應用憑證（P4-f #54）：程式碼服務 manifest 宣告的 `required_secrets`，IT Admin 在平台填寫。

- 存放：`app_secrets.value_ciphertext`
  （`SecretCipher`，與 Agent token 同一把 `SECRETS_ENCRYPTION_KEY`）。
  明文只在兩個地方出現：`PUT` 請求的 body（寫入時加密），以及部署時 worker 解密後注入 container
  的環境變數。API 回應、稽核、日誌、部署計畫都只有名稱。
- 權限：讀（名稱與是否已設定）＝專案 owner、`applications.manage` 或 `app_secrets.manage`；
  寫＝`app_secrets.manage`（IT Admin、System Admin）。
- 需要哪些名稱：測試版本與最新版本的 `app_versions.services[*].required_secrets` 聯集
  （manifest 的值在合併 PR 產生版本時寫入）；正式環境另外加上正式版本（`current_version_id`）。
- **環境**（P5-e1 #139）：測試與正式環境的憑證分開存放（`app_secrets.environment`），
  `GET|PUT /applications/{id}/secrets?environment=`（預設 `test`）。部署時只解密並注入**同一個
  環境**的憑證，正式 container 拿不到測試環境的值，反之亦然。
- 補齊後重試：`waiting_secrets` 的部署若需要的名稱（**該部署的環境**）都設定了，改回 `queued` 並重新
  交給 worker；它若是 AI 任務「測試環境部署」階段在等的部署，就讓那個階段重新排入（父任務接續）。
  正式部署（只有平台內部函式會建立，沒有公開端點）補齊後同樣重新交給 worker，走正式部署流程。
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser
from app.core.crypto import SecretCipher
from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import AgentTask, Application, AppSecret, AppVersion, Deployment, TaskEvent, User
from app.schemas.application import AppSecretItem, AppSecretsData, AppSecretsUpdate
from app.schemas.common import ErrorCode
from app.schemas.project import UserRef
from app.services import agent_tasks as tasks
from app.services.applications import ApplicationAccess
from app.services.audit import AuditRecorder
from app.services.deployments import log_entry
from app.services.project_scope import ARCHIVED

logger = get_logger(__name__)

SECRETS_PERMISSION = "app_secrets.manage"
WAITING_SECRETS = "waiting_secrets"
SECRETS_WAITING_REASON = "secrets"
DEPLOYMENT_STAGE = "deployment"
_READ_DENIED = "只有專案 owner、應用管理者或 IT Admin 可以檢視應用憑證設定"
_WRITE_DENIED = "只有 IT Admin（app_secrets.manage）可以設定應用憑證"

SecretEnvironment = Literal["test", "production"]


def required_secret_names(services: Mapping[str, Any] | None) -> dict[str, list[str]]:
    """`app_versions.services` → {憑證名稱: [需要它的服務]}（依名稱排序）。"""
    needed: dict[str, list[str]] = {}
    for service, entry in sorted((services or {}).items()):
        if not isinstance(entry, Mapping):
            continue
        for name in entry.get("required_secrets") or []:
            if isinstance(name, str):
                needed.setdefault(name, []).append(service)
    return dict(sorted(needed.items()))


async def stored_secrets(
    session: AsyncSession, application_id: uuid.UUID, environment: str = "test"
) -> dict[str, AppSecret]:
    rows = await session.scalars(
        select(AppSecret).where(
            AppSecret.application_id == application_id, AppSecret.environment == environment
        )
    )
    return {row.name: row for row in rows}


async def missing_secrets(
    session: AsyncSession,
    application_id: uuid.UUID,
    services: Mapping[str, Any] | None,
    environment: str = "test",
) -> list[str]:
    """這個版本的服務需要、但這個環境還沒設定的憑證名稱。"""
    stored = await stored_secrets(session, application_id, environment)
    return [name for name in required_secret_names(services) if name not in stored]


async def decrypt_secrets(
    session: AsyncSession,
    cipher: SecretCipher,
    application_id: uuid.UUID,
    names: Iterable[str],
    environment: str = "test",
) -> dict[str, str]:
    """解密這個環境指定名稱的憑證（只給 worker 部署時用；回傳值不可寫進日誌）。"""
    stored = await stored_secrets(session, application_id, environment)
    return {name: cipher.decrypt(stored[name].value_ciphertext) for name in names if name in stored}


async def _relevant_versions(
    session: AsyncSession, access: ApplicationAccess, environment: str = "test"
) -> list[AppVersion]:
    """需要列出憑證名稱的版本：測試版本與最新版本；正式環境再加上正式版本。"""
    application = access.application
    versions: list[AppVersion] = []
    pointers = [application.test_version_id]
    if environment == "production":
        pointers.insert(0, application.current_version_id)
    for version_id in pointers:
        if version_id is None or any(v.id == version_id for v in versions):
            continue
        found = await session.get(AppVersion, version_id)
        if found is not None:
            versions.append(found)
    latest = await session.scalar(
        select(AppVersion)
        .where(AppVersion.application_id == application.id)
        .order_by(AppVersion.version.desc())
        .limit(1)
    )
    if latest is not None and all(v.id != latest.id for v in versions):
        versions.append(latest)
    return versions


def _can_read(current: CurrentUser, access: ApplicationAccess) -> bool:
    return access.can_manage or current.has(SECRETS_PERMISSION)


async def get_app_secrets(
    session: AsyncSession,
    current: CurrentUser,
    access: ApplicationAccess,
    environment: SecretEnvironment = "test",
) -> AppSecretsData:
    if not _can_read(current, access):
        raise AppError(403, ErrorCode.FORBIDDEN, _READ_DENIED)
    required: dict[str, set[str]] = {}
    for version in await _relevant_versions(session, access, environment):
        for name, services in required_secret_names(version.services).items():
            required.setdefault(name, set()).update(services)
    stored = await stored_secrets(session, access.application.id, environment)
    user_ids = {row.updated_by for row in stored.values() if row.updated_by is not None}
    users = (
        {u.id: u for u in await session.scalars(select(User).where(User.id.in_(user_ids)))}
        if user_ids
        else {}
    )
    items: list[AppSecretItem] = []
    for name in sorted(set(required) | set(stored)):
        row = stored.get(name)
        user = users.get(row.updated_by) if row is not None and row.updated_by else None
        items.append(
            AppSecretItem(
                name=name,
                required_by=sorted(required.get(name, set())),
                is_set=row is not None,
                updated_at=row.updated_at if row is not None else None,
                updated_by=(
                    UserRef(id=user.id, employee_no=user.employee_no, username=user.username)
                    if user is not None
                    else None
                ),
            )
        )
    return AppSecretsData(
        environment=environment,
        items=items,
        missing=[item.name for item in items if item.required_by and not item.is_set],
        can_edit=current.has(SECRETS_PERMISSION),
    )


@dataclass
class ResumePlan:
    """憑證補齊後要重新交給 worker 的東西（呼叫端 commit 之後才派送）。

    `task_ids`：AI 任務在等的部署，派送父任務（`task_deployments` 記對應的部署）；
    `deployment_ids`：沒有任務在等的部署，直接派送部署任務。
    """

    task_ids: list[uuid.UUID] = field(default_factory=list)
    task_deployments: dict[uuid.UUID, uuid.UUID] = field(default_factory=dict)
    deployment_ids: list[uuid.UUID] = field(default_factory=list)
    events: list[TaskEvent] = field(default_factory=list)


async def waiting_stage(session: AsyncSession, deployment_id: uuid.UUID) -> AgentTask | None:
    """在等這筆部署補齊憑證的「測試環境部署」子任務（沒有就 None）。"""
    candidates = await session.scalars(
        select(AgentTask).where(
            AgentTask.stage == DEPLOYMENT_STAGE,
            AgentTask.status == "waiting_user",
            AgentTask.parent_task_id.is_not(None),
        )
    )
    for child in candidates:
        result = child.result or {}
        if result.get("waiting_reason") == SECRETS_WAITING_REASON and result.get(
            "deployment_id"
        ) == str(deployment_id):
            return child
    return None


async def requeue_waiting_deployments(
    session: AsyncSession, application_id: uuid.UUID
) -> ResumePlan:
    """把需要的憑證都已設定的 `waiting_secrets` 部署改回 queued（不 commit）。"""
    plan = ResumePlan()
    waiting = await session.scalars(
        select(Deployment)
        .where(Deployment.application_id == application_id, Deployment.status == WAITING_SECRETS)
        .with_for_update()
    )
    for deployment in list(waiting):
        version = await session.get(AppVersion, deployment.app_version_id)
        services = version.services if version is not None else {}
        if await missing_secrets(session, application_id, services, deployment.environment):
            continue
        deployment.status = "queued"
        deployment.log = [
            *deployment.log,
            log_entry("info", "secrets_ready", "應用憑證已補齊，重新排入部署"),
        ]
        child = await waiting_stage(session, deployment.id)
        if child is not None and child.parent_task_id is not None:
            parent = await session.get(AgentTask, child.parent_task_id, with_for_update=True)
            if parent is not None and parent.status == "waiting_user":
                plan.events.extend(await tasks.requeue_after_reply(session, parent))
                plan.task_ids.append(parent.id)
                plan.task_deployments[parent.id] = deployment.id
                continue
        plan.deployment_ids.append(deployment.id)
    return plan


async def update_app_secrets(
    session: AsyncSession,
    audit: AuditRecorder,
    current: CurrentUser,
    access: ApplicationAccess,
    cipher: SecretCipher,
    payload: AppSecretsUpdate,
    environment: SecretEnvironment = "test",
) -> ResumePlan:
    """設定或刪除這個環境的憑證並 commit；回傳要重新派送的部署與任務（由呼叫端派送）。"""
    if not current.has(SECRETS_PERMISSION):
        raise AppError(403, ErrorCode.FORBIDDEN, _WRITE_DENIED)
    if access.project.status == ARCHIVED:
        raise AppError(409, ErrorCode.CONFLICT, "已封存的專案不能設定應用憑證")
    application_id = access.application.id
    # 鎖住應用列：和建立部署（同樣先鎖應用列）排隊，重新排入時不會冒出兩筆 queued
    await session.scalar(
        select(Application)
        .where(Application.id == application_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    stored = await stored_secrets(session, application_id, environment)
    changed: list[str] = []
    removed: list[str] = []
    for name, value in sorted(payload.secrets.items()):
        row = stored.get(name)
        if value is None:
            if row is not None:
                await session.delete(row)
                removed.append(name)
            continue
        ciphertext = cipher.encrypt(value)
        if row is None:
            session.add(
                AppSecret(
                    application_id=application_id,
                    environment=environment,
                    name=name,
                    value_ciphertext=ciphertext,
                    updated_by=current.user.id,
                )
            )
        else:
            row.value_ciphertext = ciphertext
            row.updated_by = current.user.id
        changed.append(name)
    await session.flush()
    plan = await requeue_waiting_deployments(session, application_id)
    await session.commit()
    # 稽核只記名稱（不記值、不記密文）
    await audit.record(
        "application.secrets_updated",
        "application",
        application_id,
        {
            "environment": environment,
            "set": changed,
            "removed": removed,
            "requeued_deployments": [str(i) for i in plan.deployment_ids],
            "resumed_tasks": [str(i) for i in plan.task_ids],
        },
    )
    return plan


def dispatch_resume(
    plan: ResumePlan,
    *,
    enqueue_task: Callable[[uuid.UUID], None],
    enqueue_deployment: Callable[[uuid.UUID], None],
) -> list[uuid.UUID]:
    """派送重新排入的任務與部署；回傳**派送失敗的部署 id**（呼叫端用 `mark_resume_failed`
    標成失敗，不然它會一直停在 queued、擋住這個應用之後的部署）。"""
    failed: list[uuid.UUID] = []
    for task_id in plan.task_ids:
        try:
            enqueue_task(task_id)
        except Exception:
            logger.exception("secrets_resume_task_enqueue_failed", task_id=str(task_id))
            failed.append(plan.task_deployments[task_id])
    for deployment_id in plan.deployment_ids:
        try:
            enqueue_deployment(deployment_id)
        except Exception:
            logger.exception(
                "secrets_resume_deployment_enqueue_failed", deployment_id=str(deployment_id)
            )
            failed.append(deployment_id)
    return failed


async def mark_resume_failed(session: AsyncSession, deployment_ids: list[uuid.UUID]) -> None:
    """重新排入後交付 worker 失敗：還在 queued 的部署標成 failed（佇列不可用）並 commit。"""
    from app.services.deployments import QUEUE_UNAVAILABLE_MESSAGE

    for deployment_id in deployment_ids:
        deployment = await session.get(
            Deployment, deployment_id, with_for_update=True, populate_existing=True
        )
        if deployment is None or deployment.status != "queued":
            continue
        deployment.status = "failed"
        deployment.completed_at = datetime.now(UTC)
        deployment.log = [
            *deployment.log,
            log_entry(
                "error",
                "queue_unavailable",
                QUEUE_UNAVAILABLE_MESSAGE,
                error_code="QUEUE_UNAVAILABLE",
            ),
        ]
    await session.commit()
