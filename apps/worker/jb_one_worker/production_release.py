"""發布申請核准後的正式部署，與正式部署、回復完成時的後續處理（P5-e2 #77；ADR-0008）。

`run_release(release_request_id)`（worker 任務 `jb_one.run_release` 的內容）：

1. 鎖住申請；不是 `approved` → 什麼都不做（回 `skipped`，重送或已處理）。
2. **再確認一次核准紀錄**：owner 階段已核准；`code`／`destructive` 另有 IT Admin 階段核准，
   核准者不是申請者、也不是 owner 階段的核准者。不符合（不應發生）→ `failed`
   （`RELEASE_INVALID_TRANSITION`）。任務只接受 release_request_id，版本由申請決定。
3. 正式版本已經不是申請時的 `base_version_id` → `failed`（`RELEASE_BASE_CHANGED`），要重新申請。
4. 轉 `deploying`（稽核、SSE），呼叫 P5-e1 的
   `deploy_production(..., triggered_by="release", release_request_id=...)`；部署建立前就失敗
   （例如已有正式部署進行中）→ `failed`。
5. 部署結束 → `finalize_release`：成功 `deployed`；失敗（含部署當下已自動回復）`failed`，
   `deployment_id` 指向失敗的部署；還在等憑證則保持 `deploying`（補齊後由一般部署任務接手，
   結束時同樣經 `after_production_deployment` 收尾）。

`before_production_deployment`／`after_production_deployment` 由 `deploy_flow.execute_deployment`
在正式部署前後呼叫：

- 回復部署（`rollback_from` 非 NULL）開始時推 SSE `rollback.started`；結束時寫平台事件
  `deployment.rolled_back`、通知 Project owner 與 IT Admin（部署當下的自動回復、P7-h 的觀察期回復、
  手動回復都一樣）、推 SSE `rollback.completed`；成功時把被回復版本的 `deployed` 申請改成
  `rolled_back`（稽核 `release.rolled_back`）。
- 發布觸發的部署（`triggered_by=release`）結束時呼叫 `finalize_release`。
- 正式發布（不是回復）成功時開始觀察期（P7-h #60，`jb_one_worker.observation.start_observation`）。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import (
    Application,
    AppVersion,
    Deployment,
    Project,
    ReleaseApproval,
    ReleaseRequest,
    TaskEvent,
)
from app.schemas.common import ErrorCode
from app.services.events import (
    DEPLOYMENT_ROLLED_BACK,
    RELEASE_DEPLOYED,
    RELEASE_FAILED,
    emit_event,
)
from app.services.release_events import (
    ReleaseEffects,
    it_admin_ids,
    load_effects,
    notify,
    project_owner_ids,
    rollback_message,
)
from app.services.task_events import publish_events, record_event
from jb_one_worker.deploy_runtime import DeployResources, open_deploy_resources

logger = get_logger(__name__)

PRODUCTION = "production"
APPROVED = "approved"
DEPLOYING = "deploying"
DEPLOYED = "deployed"
FAILED = "failed"
ROLLED_BACK = "rolled_back"
SKIPPED = "skipped"
_TERMINAL_DEPLOYMENT = ("succeeded", "failed")


def _now() -> datetime:
    return datetime.now(UTC)


async def _publish(resources: DeployResources, events: list[TaskEvent]) -> None:
    await publish_events(resources.redis, events)


# ---- 發布 ----


def _approvals_valid(release: ReleaseRequest, approvals: list[ReleaseApproval]) -> bool:
    by_stage = {a.stage: a for a in approvals if a.decision == "approved"}
    owner = by_stage.get("owner")
    if owner is None:
        return False
    if owner.auto != (owner.approver_id == release.requested_by):
        return False  # 只有申請者本人是 owner 時才會自動通過
    if release.change_class == "dsl_only":
        return True
    admin = by_stage.get("it_admin")
    return (
        admin is not None
        and admin.approver_id != release.requested_by
        and admin.approver_id != owner.approver_id
    )


async def _fail(
    effects: ReleaseEffects, error_code: str, message: str, *, actor: uuid.UUID | None = None
) -> None:
    release = effects.release
    release.status = FAILED
    release.error_code = error_code
    release.error_message = message
    effects.audit("release.failed", actor, {"error_code": error_code})
    await effects.event(RELEASE_FAILED, release.requested_by, error_code=error_code)
    await effects.sse("release.failed", error_code=error_code)
    await effects.notify(
        f"發布失敗（{error_code}）",
        [release.requested_by, *await effects.owners()],
        body=message,
    )


async def run_release(release_request_id: uuid.UUID) -> str:
    """發布任務的入口；回傳申請最後的狀態（或 `skipped`）。"""
    async with open_deploy_resources() as resources:
        return await execute_release(resources, release_request_id)


async def execute_release(resources: DeployResources, release_request_id: uuid.UUID) -> str:
    async with resources.session_factory() as session:
        release = await session.scalar(
            select(ReleaseRequest)
            .where(ReleaseRequest.id == release_request_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if release is None or release.status != APPROVED:
            status = None if release is None else release.status
            await session.rollback()
            logger.info(
                "release_skipped", release_request_id=str(release_request_id), status=status
            )
            return SKIPPED
        effects = await load_effects(session, release)
        approvals = list(
            (
                await session.scalars(
                    select(ReleaseApproval).where(ReleaseApproval.release_request_id == release.id)
                )
            ).all()
        )
        if not _approvals_valid(release, approvals):
            await _fail(
                effects,
                ErrorCode.RELEASE_INVALID_TRANSITION,
                "核准紀錄不完整，沒有部署；請重新申請",
            )
            await session.commit()
            await _publish(resources, effects.sse_events)
            return FAILED
        application = await session.scalar(
            select(Application)
            .where(Application.id == release.application_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        assert application is not None  # noqa: S101 - FK CASCADE
        if application.current_version_id != release.base_version_id:
            await _fail(
                effects,
                ErrorCode.RELEASE_BASE_CHANGED,
                "申請後正式環境的版本已經改變（另一次發布或回復），沒有部署；請重新申請",
            )
            await session.commit()
            await _publish(resources, effects.sse_events)
            return FAILED
        final = max(approvals, key=lambda a: a.created_at)
        actor = final.approver_id
        release.status = DEPLOYING
        effects.audit("release.deploying", actor)
        await effects.sse("release.deploying")
        application_id, version_id = release.application_id, release.app_version_id
        await session.commit()
        await _publish(resources, effects.sse_events)

    from jb_one_worker.production import deploy_production

    async with resources.session_factory() as session:
        try:
            await deploy_production(
                session,
                application_id,
                version_id,
                triggered_by="release",
                release_request_id=release_request_id,
                actor_id=actor,
            )
        except AppError as exc:
            await _fail_deploying(resources, release_request_id, str(exc.code), exc.message)
            return FAILED
    return await finalize_release(resources, release_request_id)


async def _fail_deploying(
    resources: DeployResources, release_request_id: uuid.UUID, error_code: str, message: str
) -> None:
    async with resources.session_factory() as session:
        release = await session.scalar(
            select(ReleaseRequest)
            .where(ReleaseRequest.id == release_request_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if release is None or release.status != DEPLOYING:
            await session.rollback()
            return
        effects = await load_effects(session, release)
        await _fail(effects, error_code, message)
        await session.commit()
    await _publish(resources, effects.sse_events)


def _failure_of(deployment: Deployment) -> tuple[str, str]:
    last: dict[str, Any] = (deployment.log or [{}])[-1] if deployment.log else {}
    code = str(last.get("error_code") or "DEPLOY_FAILED")
    message = str(last.get("message") or "正式部署失敗")
    return code, message[:1000]


async def finalize_release(resources: DeployResources, release_request_id: uuid.UUID) -> str:
    """發布的正式部署結束後更新申請（可重複呼叫：只處理 `deploying`）；回傳申請的狀態。"""
    async with resources.session_factory() as session:
        release = await session.scalar(
            select(ReleaseRequest)
            .where(ReleaseRequest.id == release_request_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if release is None:
            await session.rollback()
            return SKIPPED
        if release.status != DEPLOYING:
            status = release.status
            await session.rollback()
            return status
        deployment = await session.scalar(
            select(Deployment)
            .where(
                Deployment.release_request_id == release.id,
                Deployment.environment == PRODUCTION,
                Deployment.triggered_by == "release",
            )
            .order_by(Deployment.created_at.desc(), Deployment.id.desc())
            .limit(1)
        )
        if deployment is None:
            await session.rollback()
            return DEPLOYING
        release.deployment_id = deployment.id
        effects = await load_effects(session, release)
        if deployment.status == "succeeded":
            release.status = DEPLOYED
            release.error_code = None
            release.error_message = None
            effects.audit("release.deployed", None, {"deployment_id": deployment.id})
            await effects.event(RELEASE_DEPLOYED, release.requested_by, deployment_id=deployment.id)
            await effects.sse("release.deployed", deployment_id=deployment.id)
            await effects.notify(
                "已部署到正式環境",
                [release.requested_by, *await effects.owners()],
            )
        elif deployment.status == "failed":
            code, message = _failure_of(deployment)
            await _fail(effects, code, message)
        status = release.status
        await session.commit()
    await _publish(resources, effects.sse_events)
    return status


# ---- 正式部署前後的掛勾（deploy_flow 呼叫） ----


async def _deployment_row(
    resources: DeployResources, deployment_id: uuid.UUID
) -> Deployment | None:
    async with resources.session_factory() as session:
        deployment: Deployment | None = await session.get(
            Deployment, deployment_id, populate_existing=True
        )
        return deployment


async def before_production_deployment(
    resources: DeployResources, deployment_id: uuid.UUID
) -> None:
    """正式回復部署開始前推 SSE `rollback.started`（失敗只記日誌）。"""
    try:
        deployment = await _deployment_row(resources, deployment_id)
        if (
            deployment is None
            or deployment.environment != PRODUCTION
            or deployment.rollback_from is None
            or deployment.status != "queued"
        ):
            return
        async with resources.session_factory() as session:
            application, from_version, to_version = await _rollback_context(session, deployment)
            event = await record_event(
                session,
                task_id=None,
                project_id=application.project_id,
                event_type="rollback.started",
                payload={
                    "deployment_id": deployment.id,
                    "application_id": application.id,
                    "triggered_by": deployment.triggered_by,
                    "from_version": from_version,
                    "to_version": to_version,
                },
            )
            await session.commit()
        await _publish(resources, [event])
    except Exception:
        logger.warning(
            "rollback_started_event_failed", deployment_id=str(deployment_id), exc_info=True
        )


async def _rollback_context(
    session: Any, deployment: Deployment
) -> tuple[Application, int | None, int]:
    application = await session.get(Application, deployment.application_id)
    target = await session.get(AppVersion, deployment.app_version_id)
    source = (
        await session.get(AppVersion, deployment.rollback_from)
        if deployment.rollback_from is not None
        else None
    )
    assert application is not None and target is not None  # noqa: S101 - FK
    return application, (source.version if source is not None else None), target.version


async def after_production_deployment(
    resources: DeployResources, deployment_id: uuid.UUID, outcome_status: str
) -> None:
    """正式部署結束後：回復的通知與事件、發布申請收尾。失敗只記日誌（部署結果已經寫入）。"""
    if outcome_status == SKIPPED:
        return
    deployment = await _deployment_row(resources, deployment_id)
    if deployment is None or deployment.environment != PRODUCTION:
        return
    if deployment.rollback_from is not None and deployment.status in _TERMINAL_DEPLOYMENT:
        try:
            await _after_rollback(resources, deployment)
        except Exception:
            logger.exception(
                "production_rollback_followup_failed", deployment_id=str(deployment_id)
            )
    if deployment.rollback_from is None and deployment.status == "succeeded":
        # 正式發布成功：開始觀察期（P7-h #60）；失敗只記日誌，不影響發布結果
        try:
            from jb_one_worker.observation import start_observation

            await start_observation(resources, deployment.id)
        except Exception:
            logger.exception("observation_start_failed", deployment_id=str(deployment_id))
    if deployment.triggered_by == "release" and deployment.release_request_id is not None:
        try:
            await finalize_release(resources, deployment.release_request_id)
        except Exception:
            logger.exception(
                "release_finalize_failed",
                deployment_id=str(deployment_id),
                release_request_id=str(deployment.release_request_id),
            )


async def _after_rollback(resources: DeployResources, deployment: Deployment) -> None:
    succeeded = deployment.status == "succeeded"
    events: list[TaskEvent] = []
    async with resources.session_factory() as session:
        application, from_version, to_version = await _rollback_context(session, deployment)
        project = await session.get(Project, application.project_id)
        rolled: list[uuid.UUID] = []
        if succeeded and deployment.rollback_from is not None:
            releases = list(
                (
                    await session.scalars(
                        select(ReleaseRequest)
                        .where(
                            ReleaseRequest.application_id == application.id,
                            ReleaseRequest.app_version_id == deployment.rollback_from,
                            ReleaseRequest.status == DEPLOYED,
                        )
                        .with_for_update()
                    )
                ).all()
            )
            for release in releases:
                effects = await load_effects(session, release)
                release.status = ROLLED_BACK
                effects.audit(
                    "release.rolled_back",
                    deployment.deployed_by if deployment.triggered_by == "user" else None,
                    {
                        "deployment_id": deployment.id,
                        "triggered_by": deployment.triggered_by,
                        "to_version": to_version,
                    },
                )
                rolled.append(release.id)
        actor = deployment.deployed_by if deployment.triggered_by == "user" else None
        await emit_event(
            session,
            DEPLOYMENT_ROLLED_BACK,
            project_id=application.project_id,
            actor_user_id=actor,
            data={
                "deployment": {
                    "id": deployment.id,
                    "triggered_by": deployment.triggered_by,
                    "result": deployment.status,
                },
                "application": {
                    "id": application.id,
                    "code": application.code,
                    "name": application.name,
                },
                "from_version": from_version,
                "to_version": to_version,
                "release_request_ids": rolled,
                "project": None if project is None else {"id": project.id, "name": project.name},
            },
        )
        recipients: list[uuid.UUID] = []
        for user_id in [
            *await project_owner_ids(session, application.project_id),
            *await it_admin_ids(session),
        ]:
            if user_id not in recipients:
                recipients.append(user_id)
        await notify(
            session,
            rollback_message(
                application,
                from_version,
                to_version,
                succeeded=succeeded,
                triggered_by=deployment.triggered_by,
            ),
            recipients,
        )
        events.append(
            await record_event(
                session,
                task_id=None,
                project_id=application.project_id,
                event_type="rollback.completed",
                payload={
                    "deployment_id": deployment.id,
                    "application_id": application.id,
                    "triggered_by": deployment.triggered_by,
                    "from_version": from_version,
                    "to_version": to_version,
                    "result": deployment.status,
                    "release_request_ids": rolled,
                },
            )
        )
        await session.commit()
    await _publish(resources, events)


# ---- 手動回復任務 ----


async def run_production_rollback(deployment_id: uuid.UUID) -> str:
    """手動回復任務的入口：只執行 `triggered_by=user`、queued 的正式回復部署。"""
    async with open_deploy_resources() as resources:
        deployment = await _deployment_row(resources, deployment_id)
        if (
            deployment is None
            or deployment.environment != PRODUCTION
            or deployment.rollback_from is None
            or deployment.triggered_by != "user"
            or deployment.status != "queued"
        ):
            logger.warning("production_rollback_task_rejected", deployment_id=str(deployment_id))
            return SKIPPED
        from jb_one_worker.deploy_flow import execute_deployment

        outcome = await execute_deployment(resources, deployment_id)
        return outcome.status
