"""發布申請的狀態機、核准規則與查詢（P5-e2 #77；ADR-0008）。

狀態：`pending → owner_approved → approved → deploying → deployed | failed`；
`deployed → rolled_back`（之後被回復）；`rejected` 可從 `pending`、`owner_approved` 進入；
`cancelled`：申請者在 `pending`、`owner_approved` 時可取消。`dsl_only` 的 owner 階段通過後
直接 `approved`（跳過 `owner_approved`）。

- 申請：Project 成員（owner 或一般成員），或有 `applications.manage`。看不到應用 404、其他 403、
  進行中 409 `RELEASE_IN_PROGRESS`、閘門 409、擋下 409 `RELEASE_SCHEMA_BLOCKED`。
- owner 階段（`pending`）：Project owner 成員，不能是申請者（403）。有 `releases.approve.admin`
  的人在 owner 階段前核准 `code`／`destructive` → 409 `RELEASE_INVALID_TRANSITION`。
- IT Admin 階段（`owner_approved`）：`releases.approve.admin`，不能是申請者，也不能是 owner 階段的
  核准者（403）。
- 退回：資格與目前階段的核准相同；意見必填（422）。
- 取消：只有申請者（403）；`pending`、`owner_approved` 以外的狀態 409。

申請者本人就是 Project owner 時，owner 階段在建立時自動通過（`release_approvals.auto=true`、稽核
`release.owner_auto_approved`）。最後一段核准時再檢查一次閘門（`release_gates`），通過才轉
`approved`，由呼叫端交給 worker（`jb_one.run_release`，只帶 release_request_id）。

**AI 不能發布**：這裡的每個函式都只給 `/api/v1` 的使用者 token 端點呼叫；Agent 沒有任何發布工具。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx
from sqlalchemy import ColumnElement, and_, exists, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser
from app.core.config import Settings
from app.core.errors import AppError
from app.models import (
    Application,
    AppVersion,
    Deployment,
    Project,
    ProjectMember,
    ReleaseApproval,
    ReleaseRequest,
    TaskEvent,
    User,
)
from app.models.release import RELEASE_ACTIVE_STATUSES
from app.schemas.common import ErrorCode
from app.schemas.project import UserRef
from app.schemas.release import (
    GateItemData,
    ReleaseApplicationRef,
    ReleaseApprovalData,
    ReleaseData,
    ReleaseDetailData,
    ReleasePreviewData,
    ReleaseVersionRef,
    SchemaCheckData,
    ServiceChangeData,
    VersionCompareLink,
)
from app.services.applications import (
    ApplicationAccess,
    application_visibility,
    serialize_deployments,
    visible_application,
)
from app.services.events import (
    RELEASE_APPROVED,
    RELEASE_FAILED,
    RELEASE_REJECTED,
    RELEASE_REQUESTED,
)
from app.services.project_scope import OWNER, membership_roles
from app.services.release_events import (
    APPROVE_ADMIN_PERMISSION,
    CHANGE_CLASS_LABELS,
    STAGE_LABELS,
    ReleaseEffects,
    load_effects,
)
from app.services.release_gates import (
    DESTRUCTIVE,
    DSL_ONLY,
    compute_change_class,
    dry_run_summary,
    evaluate_gates,
    production_dry_run,
    required_stages,
    schema_blocked_error,
    service_changes,
)

PENDING = "pending"
OWNER_APPROVED = "owner_approved"
APPROVED = "approved"
FAILED = "failed"
REJECTED = "rejected"
CANCELLED = "cancelled"
AWAITING_STATUSES = (PENDING, OWNER_APPROVED)
_NOT_FOUND = "找不到這筆發布申請"
_IN_PROGRESS = "這個應用已經有進行中的發布申請，請等它完成或取消後再申請"
_REQUEST_DENIED = "只有專案成員或應用管理者可以申請發布"
_APPROVE_DENIED = "你不能核准這個階段"
QUEUE_UNAVAILABLE_CODE = "QUEUE_UNAVAILABLE"
RELEASE_QUEUE_UNAVAILABLE_MESSAGE = "部署佇列暫時無法使用，發布沒有開始；請重新申請"


@dataclass(frozen=True)
class RequestMeta:
    """稽核要帶的請求資訊。"""

    ip: str | None = None
    request_id: str | None = None


@dataclass
class ReleaseOutcome:
    release: ReleaseRequest
    sse_events: list[TaskEvent] = field(default_factory=list)
    enqueue: bool = False


def _now() -> datetime:
    return datetime.now(UTC)


# ---- 身分 ----


async def _role_in(session: AsyncSession, user_id: uuid.UUID, project_id: uuid.UUID) -> str | None:
    return (await membership_roles(session, user_id, [project_id])).get(project_id)


async def _owner_approval(session: AsyncSession, release_id: uuid.UUID) -> ReleaseApproval | None:
    approval: ReleaseApproval | None = await session.scalar(
        select(ReleaseApproval).where(
            ReleaseApproval.release_request_id == release_id, ReleaseApproval.stage == "owner"
        )
    )
    return approval


def _owner_approver(approval: ReleaseApproval | None) -> uuid.UUID | None:
    if approval is None or approval.decision != "approved":
        return None
    return approval.approver_id


def _forbidden(message: str = _APPROVE_DENIED) -> AppError:
    return AppError(403, ErrorCode.FORBIDDEN, message)


def _invalid_transition(message: str) -> AppError:
    return AppError(409, ErrorCode.RELEASE_INVALID_TRANSITION, message)


async def _decision_stage(
    session: AsyncSession, current: CurrentUser, release: ReleaseRequest, project: Project
) -> tuple[str, uuid.UUID | None]:
    """目前的使用者能決定（核准或退回）的階段；回傳（階段, owner 階段的核准者）。"""
    me = current.user.id
    if release.status == PENDING:
        if me == release.requested_by:
            raise _forbidden("申請者不能核准自己的發布申請")
        if await _role_in(session, me, project.id) == OWNER:
            return "owner", None
        if release.change_class != DSL_ONLY and current.has(APPROVE_ADMIN_PERMISSION):
            raise _invalid_transition("Project owner 還沒核准，IT Admin 階段要等 owner 階段通過")
        raise _forbidden("只有 Project owner 可以核准這個階段")
    if release.status == OWNER_APPROVED:
        owner_approver = _owner_approver(await _owner_approval(session, release.id))
        if not current.has(APPROVE_ADMIN_PERMISSION):
            raise _forbidden("IT Admin 階段需要 releases.approve.admin 權限")
        if me == release.requested_by:
            raise _forbidden("申請者不能核准自己的發布申請")
        if me == owner_approver:
            raise _forbidden("owner 階段的核准者不能再核准 IT Admin 階段，請由另一位 IT Admin 核准")
        return "it_admin", owner_approver
    raise _invalid_transition(f"發布申請目前是 {release.status}，不能核准或退回")


def _can_request(current: CurrentUser, role: str | None) -> bool:
    return role is not None or current.has("applications.manage")


# ---- 讀取與鎖定 ----


async def active_release_id(session: AsyncSession, application_id: uuid.UUID) -> uuid.UUID | None:
    value: uuid.UUID | None = await session.scalar(
        select(ReleaseRequest.id).where(
            ReleaseRequest.application_id == application_id,
            ReleaseRequest.status.in_(RELEASE_ACTIVE_STATUSES),
        )
    )
    return value


async def _version_of(
    session: AsyncSession, application_id: uuid.UUID, version_id: uuid.UUID
) -> AppVersion:
    version = await session.get(AppVersion, version_id)
    if version is None or version.application_id != application_id:
        raise AppError(
            422,
            ErrorCode.VALIDATION_ERROR,
            "找不到這個版本，或它不屬於這個應用",
            details=[{"field": "version_id", "message": "找不到這個版本，或它不屬於這個應用"}],
        )
    if version.status == "rejected":
        raise AppError(409, ErrorCode.CONFLICT, "已退回的版本不能發布")
    return version


async def visible_release(
    session: AsyncSession, current: CurrentUser, release_id: uuid.UUID, *, lock: bool = False
) -> tuple[ReleaseRequest, ApplicationAccess]:
    """看得到所屬應用的申請；不存在或看不到都回 404（權限碼不足 403）。"""
    stmt = select(ReleaseRequest).where(ReleaseRequest.id == release_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    release = await session.scalar(stmt)
    if release is None:
        await application_visibility(session, current)
        raise AppError(404, ErrorCode.NOT_FOUND, _NOT_FOUND)
    try:
        access = await visible_application(session, current, application_id=release.application_id)
    except AppError as exc:
        if exc.status_code == 404:
            raise AppError(404, ErrorCode.NOT_FOUND, _NOT_FOUND) from None
        raise
    return release, access


# ---- 預覽與建立 ----


@dataclass
class _Evaluation:
    version: AppVersion
    base: AppVersion | None
    gates: list[GateItemData]
    gates_passed: bool
    gate_error: AppError | None
    test_deployment: dict[str, object] | None
    schema_check: SchemaCheckData | None
    schema_blocked: bool
    schema_error: AppError | None
    change_class: str | None
    services: list[ServiceChangeData]


async def _evaluate(
    session: AsyncSession,
    settings: Settings,
    transport: httpx.AsyncBaseTransport | None,
    access: ApplicationAccess,
    version_id: uuid.UUID,
    *,
    request_id: str | None,
    tolerate_runtime_errors: bool,
) -> _Evaluation:
    application = access.application
    version = await _version_of(session, application.id, version_id)
    base = (
        await session.get(AppVersion, application.current_version_id)
        if application.current_version_id is not None
        else None
    )
    report = await evaluate_gates(session, settings, application, access.project, version)
    schema_check: SchemaCheckData | None = None
    schema_error: AppError | None = None
    blocked = False
    change_class: str | None = None
    try:
        result = await production_dry_run(
            settings, transport, application.id, version.id, request_id=request_id
        )
    except AppError:
        if not tolerate_runtime_errors:
            raise
    else:
        schema_check = SchemaCheckData(**dry_run_summary(result))
        blocked = result.status == "rejected"
        if blocked:
            schema_error = schema_blocked_error(result)
        else:
            change_class = compute_change_class(base, version, result)
    services = [
        ServiceChangeData(
            name=c.name,
            status=c.status,
            from_image_digest=c.from_image_digest,
            to_image_digest=c.to_image_digest,
        )
        for c in service_changes(base.services if base else {}, version.services)
    ]
    return _Evaluation(
        version=version,
        base=base,
        gates=[GateItemData(**item.as_dict()) for item in report.items],
        gates_passed=report.passed,
        gate_error=None if report.passed else report.error(),
        test_deployment=report.test_deployment,
        schema_check=schema_check,
        schema_blocked=blocked,
        schema_error=schema_error,
        change_class=change_class,
        services=services,
    )


def _version_ref(version: AppVersion | None) -> ReleaseVersionRef | None:
    return None if version is None else ReleaseVersionRef(id=version.id, version=version.version)


async def preview_release(
    session: AsyncSession,
    settings: Settings,
    transport: httpx.AsyncBaseTransport | None,
    current: CurrentUser,
    access: ApplicationAccess,
    version_id: uuid.UUID,
    *,
    request_id: str | None = None,
) -> ReleasePreviewData:
    role = await _role_in(session, current.user.id, access.project.id)
    if not _can_request(current, role):
        raise _forbidden(_REQUEST_DENIED)
    evaluation = await _evaluate(
        session,
        settings,
        transport,
        access,
        version_id,
        request_id=request_id,
        tolerate_runtime_errors=True,
    )
    in_progress = await active_release_id(session, access.application.id)
    stages = required_stages(evaluation.change_class) if evaluation.change_class else []
    version_ref = _version_ref(evaluation.version)
    assert version_ref is not None  # noqa: S101 - 一定有版本
    return ReleasePreviewData(
        application_id=access.application.id,
        version=version_ref,
        base_version=_version_ref(evaluation.base),
        change_class=evaluation.change_class,
        required_stages=stages,
        owner_auto_approved=role == OWNER,
        gates=evaluation.gates,
        gates_passed=evaluation.gates_passed,
        schema_check=evaluation.schema_check,
        schema_blocked=evaluation.schema_blocked,
        services=evaluation.services,
        in_progress_release_id=in_progress,
        can_request=(
            evaluation.gates_passed and evaluation.change_class is not None and in_progress is None
        ),
    )


def _snapshot(evaluation: _Evaluation, settings: Settings) -> dict[str, object]:
    return {
        "checked_at": _now().isoformat(),
        "gates": [gate.model_dump(mode="json") for gate in evaluation.gates],
        "scan_status": evaluation.version.scan_status,
        "qa_status": evaluation.version.qa_status,
        "require_qa_passed": settings.release_require_qa_passed,
        "test_deployment": evaluation.test_deployment,
        "schema_check": (
            evaluation.schema_check.model_dump(mode="json") if evaluation.schema_check else None
        ),
        "services": [s.model_dump(mode="json") for s in evaluation.services],
    }


async def create_release(
    session: AsyncSession,
    settings: Settings,
    transport: httpx.AsyncBaseTransport | None,
    current: CurrentUser,
    access: ApplicationAccess,
    version_id: uuid.UUID,
    note: str | None,
    meta: RequestMeta,
) -> ReleaseOutcome:
    """順序：403 → 422（版本）→ 409 進行中 → 409 閘門 → runtime dry-run（409 擋下／503）。"""
    application = access.application
    me = current.user.id
    role = await _role_in(session, me, access.project.id)
    if not _can_request(current, role):
        raise _forbidden(_REQUEST_DENIED)
    await _version_of(session, application.id, version_id)
    if await active_release_id(session, application.id) is not None:
        raise AppError(409, ErrorCode.RELEASE_IN_PROGRESS, _IN_PROGRESS)
    evaluation = await _evaluate(
        session,
        settings,
        transport,
        access,
        version_id,
        request_id=meta.request_id,
        tolerate_runtime_errors=False,
    )
    if evaluation.gate_error is not None:
        raise evaluation.gate_error
    if evaluation.schema_error is not None:
        raise evaluation.schema_error
    assert evaluation.change_class is not None  # noqa: S101 - 沒被擋下就有類型

    # 鎖應用列：正式版本（base）在建立當下固定；同時申請由部分唯一索引擋
    locked = await session.scalar(
        select(Application)
        .where(Application.id == application.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert locked is not None  # noqa: S101 - 剛讀過
    base_id = locked.current_version_id
    base = evaluation.base
    if base_id != (base.id if base is not None else None):
        # 檢查到鎖定之間正式版本被改變（另一個發布剛完成）：dry-run 的基準已經不對
        await session.rollback()
        raise AppError(
            409, ErrorCode.RELEASE_BASE_CHANGED, "正式環境的版本剛剛改變，請重新申請發布"
        )
    change_class = evaluation.change_class
    release = ReleaseRequest(
        id=uuid.uuid4(),
        application_id=application.id,
        app_version_id=evaluation.version.id,
        base_version_id=base_id,
        change_class=change_class,
        status=PENDING,
        requested_by=me,
        note=note,
        gate_snapshot=_snapshot(evaluation, settings),
    )
    session.add(release)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        raise AppError(409, ErrorCode.RELEASE_IN_PROGRESS, _IN_PROGRESS) from None
    evaluation.version.change_class = change_class
    # 觀察期失敗時能不能自動回復（P7-h #60，ADR-0008）：破壞性變更交給人判斷
    evaluation.version.rollback_safe = change_class != DESTRUCTIVE

    effects = ReleaseEffects(
        session,
        release,
        locked,
        access.project,
        evaluation.version,
        base,
        ip=meta.ip,
        request_id=meta.request_id,
    )
    effects.audit(
        "release.requested",
        me,
        {"note": note, "required_stages": required_stages(change_class)},
    )
    await effects.event(RELEASE_REQUESTED, me)
    await effects.sse("release.requested")
    owners = await effects.owners()
    label = CHANGE_CLASS_LABELS[change_class]
    await effects.notify(
        f"新的發布申請（{label}）",
        owners,
        exclude=[me],
        body="請到「發布核准」檢視閘門結果與版本差異後核准或退回",
    )
    outcome = ReleaseOutcome(release, effects.sse_events)
    if role == OWNER:
        session.add(
            ReleaseApproval(
                release_request_id=release.id,
                stage="owner",
                approver_id=me,
                decision="approved",
                comment=None,
                auto=True,
            )
        )
        effects.audit("release.owner_auto_approved", me, {"stage": "owner", "auto": True})
        await effects.event(RELEASE_APPROVED, me, stage="owner", auto=True)
        await effects.sse("release.approved", stage="owner", auto=True)
        outcome.enqueue = await _advance(effects, me, owner_approver=me)
    await session.commit()
    return outcome


async def _advance(
    effects: ReleaseEffects, approver: uuid.UUID, *, owner_approver: uuid.UUID | None
) -> bool:
    """owner 階段通過後：`dsl_only` 直接 approved（回 True＝交給 worker），否則等 IT Admin。"""
    release = effects.release
    if release.change_class == DSL_ONLY:
        release.status = APPROVED
        release.decided_at = _now()
        return True
    release.status = OWNER_APPROVED
    await effects.notify(
        f"等待 IT Admin 核准（{CHANGE_CLASS_LABELS[release.change_class]}）",
        await effects.it_admins(),
        exclude=[release.requested_by, owner_approver, approver],
        body="Project owner 已核准；有程式碼服務或破壞性變更的版本還需要 IT Admin 核准",
    )
    return False


# ---- 核准、退回、取消 ----


async def approve_release(
    session: AsyncSession,
    settings: Settings,
    current: CurrentUser,
    release_id: uuid.UUID,
    comment: str | None,
    meta: RequestMeta,
) -> ReleaseOutcome:
    release, access = await visible_release(session, current, release_id, lock=True)
    stage, _ = await _decision_stage(session, current, release, access.project)
    me = current.user.id
    final = stage == "it_admin" or release.change_class == DSL_ONLY
    if final:
        version = await session.get(AppVersion, release.app_version_id)
        assert version is not None  # noqa: S101 - FK RESTRICT
        report = await evaluate_gates(
            session, settings, access.application, access.project, version
        )
        if not report.passed:
            await session.rollback()
            raise report.error()
    effects = await load_effects(session, release, ip=meta.ip, request_id=meta.request_id)
    session.add(
        ReleaseApproval(
            release_request_id=release.id,
            stage=stage,
            approver_id=me,
            decision="approved",
            comment=comment,
            auto=False,
        )
    )
    outcome = ReleaseOutcome(release)
    if stage == "owner":
        outcome.enqueue = await _advance(effects, me, owner_approver=me)
    else:
        release.status = APPROVED
        release.decided_at = _now()
        outcome.enqueue = True
    effects.audit("release.approved", me, {"stage": stage, "comment": comment, "final": final})
    await effects.event(RELEASE_APPROVED, me, stage=stage, auto=False, final=final)
    await effects.sse("release.approved", stage=stage, auto=False)
    await effects.notify(
        f"{STAGE_LABELS[stage]} 已核准"
        + ("，開始部署到正式環境" if outcome.enqueue else "，等待 IT Admin 核准"),
        [release.requested_by, *await effects.owners()],
        exclude=[me],
    )
    outcome.sse_events = effects.sse_events
    await session.commit()
    return outcome


async def reject_release(
    session: AsyncSession,
    current: CurrentUser,
    release_id: uuid.UUID,
    comment: str,
    meta: RequestMeta,
) -> ReleaseOutcome:
    release, access = await visible_release(session, current, release_id, lock=True)
    stage, _ = await _decision_stage(session, current, release, access.project)
    me = current.user.id
    effects = await load_effects(session, release, ip=meta.ip, request_id=meta.request_id)
    session.add(
        ReleaseApproval(
            release_request_id=release.id,
            stage=stage,
            approver_id=me,
            decision="rejected",
            comment=comment,
            auto=False,
        )
    )
    release.status = REJECTED
    release.decided_at = _now()
    effects.audit("release.rejected", me, {"stage": stage, "comment": comment})
    await effects.event(RELEASE_REJECTED, me, stage=stage)
    await effects.sse("release.rejected", stage=stage)
    await effects.notify(
        f"{STAGE_LABELS[stage]} 退回了發布申請",
        [release.requested_by, *await effects.owners()],
        exclude=[me],
        body="退回意見請見發布申請明細",
    )
    await session.commit()
    return ReleaseOutcome(release, effects.sse_events)


async def cancel_release(
    session: AsyncSession, current: CurrentUser, release_id: uuid.UUID, meta: RequestMeta
) -> ReleaseOutcome:
    release, _ = await visible_release(session, current, release_id, lock=True)
    if release.requested_by != current.user.id:
        raise _forbidden("只有申請者可以取消發布申請")
    if release.status not in AWAITING_STATUSES:
        raise _invalid_transition(f"發布申請目前是 {release.status}，不能取消")
    effects = await load_effects(session, release, ip=meta.ip, request_id=meta.request_id)
    release.status = CANCELLED
    release.decided_at = _now()
    effects.audit("release.cancelled", current.user.id)
    await session.commit()
    return ReleaseOutcome(release)


async def mark_enqueue_failed(session: AsyncSession, release_id: uuid.UUID) -> list[TaskEvent]:
    """交給 worker 失敗：還在 approved 的申請轉 failed（要重新申請）。"""
    release = await session.scalar(
        select(ReleaseRequest)
        .where(ReleaseRequest.id == release_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if release is None or release.status != APPROVED:
        await session.rollback()
        return []
    effects = await load_effects(session, release)
    release.status = FAILED
    release.error_code = QUEUE_UNAVAILABLE_CODE
    release.error_message = RELEASE_QUEUE_UNAVAILABLE_MESSAGE
    effects.audit("release.failed", None, {"error_code": QUEUE_UNAVAILABLE_CODE})
    await effects.event(RELEASE_FAILED, release.requested_by, error_code=QUEUE_UNAVAILABLE_CODE)
    await effects.sse("release.failed", error_code=QUEUE_UNAVAILABLE_CODE)
    await effects.notify(
        "發布失敗（部署佇列無法使用）",
        [release.requested_by, *await effects.owners()],
        body=RELEASE_QUEUE_UNAVAILABLE_MESSAGE,
    )
    await session.commit()
    return effects.sse_events


# ---- 列表與明細 ----


def _awaiting_condition(current: CurrentUser) -> ColumnElement[bool]:
    """待我核准：owner 階段（我是 Project owner）或 IT Admin 階段（不是 owner 核准者）。"""
    me = current.user.id
    owner_stage = and_(
        ReleaseRequest.status == PENDING,
        ReleaseRequest.requested_by != me,
        exists().where(
            ProjectMember.project_id == Application.project_id,
            ProjectMember.user_id == me,
            ProjectMember.role == OWNER,
        ),
    )
    if not current.has(APPROVE_ADMIN_PERMISSION):
        return owner_stage
    admin_stage = and_(
        ReleaseRequest.status == OWNER_APPROVED,
        ReleaseRequest.requested_by != me,
        ~exists().where(
            ReleaseApproval.release_request_id == ReleaseRequest.id,
            ReleaseApproval.stage == "owner",
            ReleaseApproval.approver_id == me,
        ),
    )
    return or_(owner_stage, admin_stage)


async def list_releases(
    session: AsyncSession,
    current: CurrentUser,
    *,
    application_id: uuid.UUID | None = None,
    status: str | None = None,
    awaiting_me: bool = False,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[ReleaseData], int]:
    visibility = await application_visibility(session, current)
    conditions: list[ColumnElement[bool]] = []
    if visibility is not None:
        conditions.append(visibility)
    if application_id is not None:
        conditions.append(ReleaseRequest.application_id == application_id)
    if status is not None:
        conditions.append(ReleaseRequest.status == status)
    if awaiting_me:
        conditions.append(_awaiting_condition(current))
    base = (
        select(ReleaseRequest)
        .join(Application, Application.id == ReleaseRequest.application_id)
        .where(*conditions)
    )
    total = await session.scalar(select(func.count()).select_from(base.subquery()))
    rows = list(
        (
            await session.scalars(
                base.order_by(ReleaseRequest.created_at.desc(), ReleaseRequest.id.desc())
                .limit(page_size)
                .offset((page - 1) * page_size)
            )
        ).all()
    )
    return await serialize_releases(session, current, rows), int(total or 0)


def _user_ref(user: User | None) -> UserRef | None:
    if user is None:
        return None
    return UserRef(id=user.id, employee_no=user.employee_no, username=user.username)


async def serialize_releases(
    session: AsyncSession, current: CurrentUser, releases: Sequence[ReleaseRequest]
) -> list[ReleaseData]:
    if not releases:
        return []
    app_ids = {r.application_id for r in releases}
    applications = {
        a.id: a
        for a in await session.scalars(select(Application).where(Application.id.in_(app_ids)))
    }
    version_ids = {r.app_version_id for r in releases} | {
        r.base_version_id for r in releases if r.base_version_id is not None
    }
    versions = {
        v.id: v
        for v in await session.scalars(select(AppVersion).where(AppVersion.id.in_(version_ids)))
    }
    users = {
        u.id: u
        for u in await session.scalars(
            select(User).where(User.id.in_({r.requested_by for r in releases}))
        )
    }
    owner_approvers = {
        release_id: approver
        for release_id, approver in await session.execute(
            select(ReleaseApproval.release_request_id, ReleaseApproval.approver_id).where(
                ReleaseApproval.release_request_id.in_([r.id for r in releases]),
                ReleaseApproval.stage == "owner",
                ReleaseApproval.decision == "approved",
            )
        )
    }
    roles = await membership_roles(
        session, current.user.id, list({a.project_id for a in applications.values()})
    )
    me = current.user.id
    is_admin = current.has(APPROVE_ADMIN_PERMISSION)
    items: list[ReleaseData] = []
    for release in releases:
        application = applications[release.application_id]
        version = versions[release.app_version_id]
        awaiting = release.status in AWAITING_STATUSES
        if release.status == PENDING:
            stage: str | None = "owner"
            can_approve = me != release.requested_by and roles.get(application.project_id) == OWNER
        elif release.status == OWNER_APPROVED:
            stage = "it_admin"
            can_approve = (
                is_admin and me != release.requested_by and me != owner_approvers.get(release.id)
            )
        else:
            stage, can_approve = None, False
        base_version_ref = (
            _version_ref(versions.get(release.base_version_id)) if release.base_version_id else None
        )
        items.append(
            ReleaseData(
                id=release.id,
                application=ReleaseApplicationRef(
                    id=application.id,
                    code=application.code,
                    name=application.name,
                    project_id=application.project_id,
                ),
                version=ReleaseVersionRef(id=version.id, version=version.version),
                base_version=base_version_ref,
                change_class=release.change_class,
                status=release.status,
                current_stage=stage,
                required_stages=required_stages(release.change_class),
                requested_by=_user_ref(users.get(release.requested_by)),
                note=release.note,
                scan_status=version.scan_status,
                qa_status=version.qa_status,
                deployment_id=release.deployment_id,
                decided_at=release.decided_at,
                error_code=release.error_code,
                error_message=release.error_message,
                can_approve=can_approve,
                can_cancel=awaiting and me == release.requested_by,
                created_at=release.created_at,
                updated_at=release.updated_at,
            )
        )
    return items


async def release_detail(
    session: AsyncSession, current: CurrentUser, release: ReleaseRequest
) -> ReleaseDetailData:
    await session.refresh(release)
    (summary,) = await serialize_releases(session, current, [release])
    approvals = list(
        (
            await session.scalars(
                select(ReleaseApproval)
                .where(ReleaseApproval.release_request_id == release.id)
                .order_by(ReleaseApproval.created_at, ReleaseApproval.stage)
            )
        ).all()
    )
    approvers = (
        {
            u.id: u
            for u in await session.scalars(
                select(User).where(User.id.in_({a.approver_id for a in approvals}))
            )
        }
        if approvals
        else {}
    )
    deployment = None
    if release.deployment_id is not None:
        row = await session.get(Deployment, release.deployment_id)
        if row is not None:
            version_number = await session.scalar(
                select(AppVersion.version).where(AppVersion.id == row.app_version_id)
            )
            assert version_number is not None  # noqa: S101 - FK RESTRICT
            (deployment,) = await serialize_deployments(session, [(row, version_number)])
    compare = None
    if release.base_version_id is not None:
        compare = VersionCompareLink(
            from_version_id=release.base_version_id,
            to_version_id=release.app_version_id,
            api_path=(
                f"/api/v1/applications/{release.application_id}/versions/compare"
                f"?from={release.base_version_id}&to={release.app_version_id}"
            ),
        )
    return ReleaseDetailData(
        **summary.model_dump(),
        approvals=[
            ReleaseApprovalData(
                id=a.id,
                stage=a.stage,
                approver=_user_ref(approvers.get(a.approver_id)),
                decision=a.decision,
                comment=a.comment,
                auto=a.auto,
                created_at=a.created_at,
            )
            for a in approvals
        ],
        gate_snapshot=release.gate_snapshot,
        compare=compare,
        deployment=deployment,
    )
