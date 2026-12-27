"""QA 執行（P5-b1 #75）：建立、取消、查詢、日誌、測試案例、通過率。api 與 worker 共用。

權限（不新增權限碼）：
- 觸發與取消：看得到應用，而且是 Project 成員（任何角色）或有 `applications.manage`；Auditor
  （`applications.read`，不是成員）看得到但觸發 403；看不到應用 404。
- 讀取（列表、明細、日誌、測試案例）：看得到應用就能讀（Auditor 經 `applications.read`）。

建立的檢查順序：權限 403 → 專案已封存 409 → 版本（省略＝目前的測試版本）不存在或不屬於這個應用 422
→ 版本沒有成功部署到測試環境 409 `APP_NOT_DEPLOYED` → 同一個應用已有 queued／running 的執行 409
`QA_RUN_IN_PROGRESS`（部分唯一索引保證並行時也只有一筆）。

執行由 worker（`jb_one_worker.qa_runs`）完成。`app_versions.qa_status`：開始 `running`，結束
`passed`／`failed`；`error`、`cancelled` 時回到 `not_run`。
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser
from app.core.config import QaSettings
from app.core.errors import AppError
from app.models import (
    Application,
    AppVersion,
    Deployment,
    Project,
    QaRun,
    TestCase,
    TestResult,
    User,
)
from app.models.qa import QA_RUN_ACTIVE_STATUSES
from app.schemas.common import ErrorCode
from app.schemas.qa import (
    QaApplicationRef,
    QaPassRate,
    QaResultData,
    QaRunData,
    QaRunDetailData,
    QaRunLogData,
    QaTestCaseRef,
    QaUserRef,
    TestCaseData,
)
from app.services.applications import ApplicationAccess
from app.services.code_service_builds import resolve_log_path
from app.services.log_sanitizer import scrub_secrets
from app.services.project_scope import ARCHIVED, membership_roles
from app.services.qa_events import record_qa_completion

QA_CASE_TYPES = ("api", "permission", "workflow", "unit", "e2e")
RESULT_STATUSES = ("passed", "failed", "error", "skipped")
FAILED_CASES_LIMIT = 20
PASS_RATE_DAYS = 30
_RUN_DENIED = "只有專案成員或應用管理者可以執行或取消 QA"
IN_PROGRESS_MESSAGE = "這個應用已有 QA 正在執行，請等它完成或先取消"


def now() -> datetime:
    return datetime.now(UTC)


# ---- 權限 ----


async def can_run_qa(session: AsyncSession, current: CurrentUser, project_id: uuid.UUID) -> bool:
    if current.has("applications.manage"):
        return True
    roles = await membership_roles(session, current.user.id, [project_id])
    return project_id in roles


async def runnable_projects(
    session: AsyncSession, current: CurrentUser, project_ids: Iterable[uuid.UUID]
) -> set[uuid.UUID]:
    wanted = list(set(project_ids))
    if current.has("applications.manage"):
        return set(wanted)
    return set((await membership_roles(session, current.user.id, wanted)).keys())


# ---- 摘要 ----


def empty_counts() -> dict[str, int]:
    return dict.fromkeys(("total", *RESULT_STATUSES), 0)


def build_summary(results: Sequence[tuple[str, str, str]]) -> dict[str, Any]:
    """（類型, 標題, 結果）的清單 → summary JSON。"""
    summary: dict[str, Any] = empty_counts()
    by_type: dict[str, dict[str, int]] = {}
    failed_cases: list[dict[str, str]] = []
    for case_type, title, status in results:
        summary["total"] += 1
        summary[status] += 1
        bucket = by_type.setdefault(case_type, empty_counts())
        bucket["total"] += 1
        bucket[status] += 1
        if status in ("failed", "error") and len(failed_cases) < FAILED_CASES_LIMIT:
            failed_cases.append({"title": title, "type": case_type})
    summary["by_type"] = {key: by_type[key] for key in QA_CASE_TYPES if key in by_type}
    summary["failed_cases"] = failed_cases
    return summary


def initial_summary() -> dict[str, Any]:
    return {**empty_counts(), "by_type": {}, "failed_cases": []}


# ---- 建立與取消 ----


async def _tested_version(
    session: AsyncSession, application: Application, version_id: uuid.UUID | None
) -> AppVersion:
    target_id = version_id or application.test_version_id
    if target_id is None:
        raise AppError(409, ErrorCode.APP_NOT_DEPLOYED, "這個應用還沒有部署到測試環境，不能執行 QA")
    version = await session.get(AppVersion, target_id)
    if version is None or version.application_id != application.id:
        raise AppError(
            422,
            ErrorCode.VALIDATION_ERROR,
            "找不到這個版本，或它不屬於這個應用",
            details=[{"field": "version_id", "message": "找不到這個版本，或它不屬於這個應用"}],
        )
    deployed = await session.scalar(
        select(Deployment.id)
        .where(
            Deployment.application_id == application.id,
            Deployment.app_version_id == version.id,
            Deployment.environment == "test",
            Deployment.status == "succeeded",
        )
        .limit(1)
    )
    if deployed is None:
        raise AppError(
            409, ErrorCode.APP_NOT_DEPLOYED, f"v{version.version} 沒有部署到測試環境，不能執行 QA"
        )
    return version


async def active_run_id(session: AsyncSession, application_id: uuid.UUID) -> uuid.UUID | None:
    value: uuid.UUID | None = await session.scalar(
        select(QaRun.id).where(
            QaRun.application_id == application_id, QaRun.status.in_(QA_RUN_ACTIVE_STATUSES)
        )
    )
    return value


async def start_run(
    session: AsyncSession,
    application: Application,
    version_id: uuid.UUID | None,
    *,
    triggered_by: str,
    requested_by: uuid.UUID | None,
    task_id: uuid.UUID | None = None,
) -> QaRun:
    """建立 `queued` 的 QA 執行並 commit（版本與進行中的檢查見模組說明）。"""
    version = await _tested_version(session, application, version_id)
    if await active_run_id(session, application.id) is not None:
        raise AppError(409, ErrorCode.QA_RUN_IN_PROGRESS, IN_PROGRESS_MESSAGE)
    run = QaRun(
        application_id=application.id,
        app_version_id=version.id,
        task_id=task_id,
        status="queued",
        triggered_by=triggered_by,
        requested_by=requested_by,
        summary=initial_summary(),
    )
    session.add(run)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise AppError(409, ErrorCode.QA_RUN_IN_PROGRESS, IN_PROGRESS_MESSAGE) from None
    await session.refresh(run)
    return run


async def create_run(
    session: AsyncSession,
    current: CurrentUser,
    access: ApplicationAccess,
    version_id: uuid.UUID | None,
) -> QaRun:
    if not await can_run_qa(session, current, access.project.id):
        raise AppError(403, ErrorCode.FORBIDDEN, _RUN_DENIED)
    if access.project.status == ARCHIVED:
        raise AppError(409, ErrorCode.CONFLICT, "已封存的專案不能執行 QA")
    return await start_run(
        session,
        access.application,
        version_id,
        triggered_by="user",
        requested_by=current.user.id,
    )


async def finish_without_running(
    session: AsyncSession, run: QaRun, status: str, error_code: str | None, message: str
) -> None:
    """還沒開始（queued）就結束：佇列無法使用等。

    版本的 qa_status 不受影響（還沒改成 running）。
    """
    run.status = status
    run.error_code = error_code
    run.error_message = message
    run.completed_at = now()
    application = await session.get(Application, run.application_id)
    version = await session.get(AppVersion, run.app_version_id)
    assert application is not None and version is not None  # noqa: S101 - FK
    await record_qa_completion(session, run, application, version)


async def cancel_run(
    session: AsyncSession, current: CurrentUser, run: QaRun, project: Project
) -> QaRun:
    """queued 直接取消；running 標成 cancelled。

    worker 在下一個案例之前看到並停下，之後不再呼叫 runtime。
    """
    if not await can_run_qa(session, current, project.id):
        raise AppError(403, ErrorCode.FORBIDDEN, _RUN_DENIED)
    locked = await session.get(QaRun, run.id, with_for_update=True, populate_existing=True)
    assert locked is not None  # noqa: S101 - 剛剛才讀到
    if locked.status not in QA_RUN_ACTIVE_STATUSES:
        raise AppError(409, ErrorCode.CONFLICT, f"這次 QA 已經結束（{locked.status}），不能取消")
    was_running = locked.status == "running"
    locked.status = "cancelled"
    locked.error_code = None
    locked.error_message = "使用者取消"
    locked.completed_at = now()
    if was_running:
        version = await session.get(AppVersion, locked.app_version_id, with_for_update=True)
        if version is not None and version.qa_status == "running":
            version.qa_status = "not_run"
    await session.commit()
    await session.refresh(locked)
    return locked


# ---- 查詢與序列化 ----


async def visible_run(
    session: AsyncSession, current: CurrentUser, run_id: uuid.UUID
) -> tuple[QaRun, ApplicationAccess]:
    """看得到所屬應用才回傳；不存在或看不到都是 404。"""
    from app.services.applications import application_visibility, visible_application

    run = await session.get(QaRun, run_id)
    if run is None:
        await application_visibility(session, current)
        raise AppError(404, ErrorCode.NOT_FOUND, "找不到這次 QA 執行")
    try:
        access = await visible_application(session, current, application_id=run.application_id)
    except AppError as exc:
        if exc.status_code == 404:
            raise AppError(404, ErrorCode.NOT_FOUND, "找不到這次 QA 執行") from None
        raise
    return run, access


@dataclass(frozen=True)
class _RunContext:
    applications: Mapping[uuid.UUID, Application]
    versions: Mapping[uuid.UUID, int]
    users: Mapping[uuid.UUID, User]
    runnable: set[uuid.UUID]


async def _context(
    session: AsyncSession, current: CurrentUser, runs: Sequence[QaRun]
) -> _RunContext:
    app_ids = {r.application_id for r in runs}
    applications = (
        {
            a.id: a
            for a in await session.scalars(select(Application).where(Application.id.in_(app_ids)))
        }
        if app_ids
        else {}
    )
    version_ids = {r.app_version_id for r in runs}
    versions = (
        {
            row.id: row.version
            for row in await session.execute(
                select(AppVersion.id, AppVersion.version).where(AppVersion.id.in_(version_ids))
            )
        }
        if version_ids
        else {}
    )
    user_ids = {r.requested_by for r in runs if r.requested_by is not None}
    users = (
        {u.id: u for u in await session.scalars(select(User).where(User.id.in_(user_ids)))}
        if user_ids
        else {}
    )
    runnable = await runnable_projects(
        session, current, (a.project_id for a in applications.values())
    )
    return _RunContext(applications, versions, users, runnable)


def _app_ref(application: Application) -> QaApplicationRef:
    return QaApplicationRef(
        id=application.id,
        code=application.code,
        name=application.name,
        project_id=application.project_id,
    )


def _serialize(run: QaRun, ctx: _RunContext) -> QaRunData:
    application = ctx.applications[run.application_id]
    can_run = application.project_id in ctx.runnable
    user = ctx.users.get(run.requested_by) if run.requested_by else None
    summary = {**initial_summary(), **(run.summary or {})}
    return QaRunData(
        id=run.id,
        application=_app_ref(application),
        app_version_id=run.app_version_id,
        version=ctx.versions.get(run.app_version_id, 0),
        task_id=run.task_id,
        status=run.status,
        triggered_by=run.triggered_by,
        requested_by=QaUserRef(id=user.id, username=user.username) if user else None,
        summary=summary,
        error_code=run.error_code,
        error_message=run.error_message,
        started_at=run.started_at,
        completed_at=run.completed_at,
        created_at=run.created_at,
        updated_at=run.updated_at,
        can_cancel=can_run and run.status in QA_RUN_ACTIVE_STATUSES,
        can_run=can_run,
    )


async def serialize_runs(
    session: AsyncSession, current: CurrentUser, runs: Sequence[QaRun]
) -> list[QaRunData]:
    ctx = await _context(session, current, runs)
    return [_serialize(run, ctx) for run in runs]


async def run_detail(session: AsyncSession, current: CurrentUser, run: QaRun) -> QaRunDetailData:
    [data] = await serialize_runs(session, current, [run])
    rows = await session.execute(
        select(TestResult, TestCase)
        .join(TestCase, TestCase.id == TestResult.test_case_id)
        .where(TestResult.qa_run_id == run.id)
        .order_by(TestResult.created_at, TestResult.id)
    )
    results = [
        QaResultData(
            id=result.id,
            test_case=QaTestCaseRef(
                id=case.id,
                type=case.type,
                source=case.source,
                title=case.title,
                fingerprint=case.fingerprint,
            ),
            status=result.status,
            duration_ms=result.duration_ms,
            message=result.message,
            log_excerpt=result.log_excerpt,
            created_at=result.created_at,
        )
        for result, case in rows.all()
    ]
    return QaRunDetailData(**data.model_dump(), results=results)


def read_run_log(run: QaRun, settings: QaSettings) -> QaRunLogData:
    path = resolve_log_path(settings.qa_log_root, run.log_path) if run.log_path else None
    if path is None or not path.is_file():
        return QaRunLogData(qa_run_id=run.id, available=False, content="", size=0, truncated=False)
    size = path.stat().st_size
    limit = settings.qa_log_tail_bytes
    with path.open("rb") as handle:
        if size > limit:
            handle.seek(size - limit)
        data = handle.read(limit)
    content = data.decode("utf-8", errors="replace")
    if size > limit:
        content = content.split("\n", 1)[-1]
    return QaRunLogData(
        qa_run_id=run.id,
        available=True,
        content=scrub_secrets(content),
        size=size,
        truncated=size > limit,
    )


def serialize_test_cases(cases: Sequence[TestCase]) -> list[TestCaseData]:
    return [
        TestCaseData(
            id=case.id,
            app_version_id=case.app_version_id,
            type=case.type,
            source=case.source,
            title=case.title,
            steps=list(case.steps),
            expected=dict(case.expected),
            fingerprint=case.fingerprint,
            created_at=case.created_at,
        )
        for case in cases
    ]


async def pass_rates(
    session: AsyncSession, application_ids: Sequence[uuid.UUID]
) -> list[QaPassRate]:
    """各應用最近 30 天已完成（passed／failed）的執行的通過率；依應用名稱排序。"""
    if not application_ids:
        return []
    since = now() - timedelta(days=PASS_RATE_DAYS)
    rows = await session.execute(
        select(QaRun.application_id, QaRun.status, func.count())
        .where(
            QaRun.application_id.in_(list(application_ids)),
            QaRun.status.in_(("passed", "failed")),
            QaRun.completed_at >= since,
        )
        .group_by(QaRun.application_id, QaRun.status)
    )
    counts: dict[uuid.UUID, Counter[str]] = {}
    for application_id, status, count in rows.all():
        counts.setdefault(application_id, Counter())[status] += int(count)
    applications = await session.scalars(
        select(Application).where(Application.id.in_(list(application_ids)))
    )
    rates: list[QaPassRate] = []
    for application in sorted(applications, key=lambda a: (a.name, a.code)):
        counter = counts.get(application.id, Counter())
        total = counter["passed"] + counter["failed"]
        rates.append(
            QaPassRate(
                application=_app_ref(application),
                total=total,
                passed=counter["passed"],
                rate=(counter["passed"] / total) if total else None,
            )
        )
    return rates
