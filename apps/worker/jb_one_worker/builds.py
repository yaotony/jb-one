"""執行一次程式碼服務建置（sandbox-worker，P4-c #51）。

流程（狀態機見 `app.services.code_service_builds`）：

1. 鎖住建置；不是 `queued` 就略過（Celery 重送時不重複執行）。
2. 取併發名額（Redis sorted set，`SANDBOX_MAX_CONCURRENT_BUILDS`，做法同 Phase 2 #29）：
   滿了就把建置放進等待佇列（`{prefix}:waiting`，分數＝建立時間），狀態維持 `queued`。
3. `queued → building`（`build.started`），Gitea 狀態檢查設 pending。
4. 解密該應用 repo 的 Agent token、建只限這個 repo 的 Git client，交給 Sandbox runner：
   `build` 失敗 → `failed`（checks 只有 build 一項）。
5. `building → checking`，`run_checks` 的每一項各推一個 `build.check`；接著跑資安掃描
   （P5-c #74，`runner.scan`：semgrep、trivy_image、gitleaks），依門檻與例外判定
   （`app.services.security_gate`），finding 寫進 `security_findings`。掃描沒過＝建置沒過，
   A06／A07 的自動修正迴圈照其他檢查失敗一樣接手；弱點資料庫過期（`SECURITY_DB_STALE`）或
   掃描工具無法執行（`SANDBOX_UNAVAILABLE`）是平台問題，不交給 Agent 修。
6. 全部通過 → `passed`（`build.completed`、Gitea success）；
   否則 `failed`（`build.failed`、Gitea failure；Sandbox 本身不可用時 Gitea 設 error）。
7. 不論結果：`runner.release`（清掉 image 與暫存來源碼）、釋放名額，
   照建立時間（FIFO）派送等待中的建置。

日誌寫到 `BUILD_LOG_ROOT/<service_id>/<build_id>.log`（逐行加時間、遮掉秘密、超過上限不再寫）。

合併後的正式 image（`trigger=merge`，P4-f #54）：PR 合併後以 main commit 建置，**不再跑品質檢查**
（同一份服務目錄已在 feature branch 的 head 通過檢查，合併閘門也確認過），改成把 image 推到內部
registry：checks 是 `build`、`trivy_image`、`push` 三項，`push` 的 `details[0]` 是以 digest 鎖定的
完整參照（`repository@sha256:...`），`image_digest` 是 registry 的 digest。
推送失敗＝平台問題（error）。
`push` **之前**先跑 `trivy_image`（P5-c #74）：模板沒有 lockfile，合併後重建可能裝到不同版本的
套件，不能只信 feature branch 的結果；沒過就不推送，`error_code=SECURITY_GATE_BLOCKED`
（部署階段以同一個代碼失敗），弱點資料庫過期是 `SECURITY_DB_STALE`。
"""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any

from jb_one_git import GitClient, GitError, StatusState
from jb_one_sandbox import (
    BUILD,
    SECURITY_CHECKS,
    TRIVY_IMAGE,
    BuiltImage,
    CheckResult,
    SandboxError,
    SandboxRunner,
    SandboxUnavailableError,
    ServiceSpec,
    redact_secrets,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.models import Application, CodeService, CodeServiceBuild, TaskEvent
from app.schemas.common import ErrorCode
from app.services.applications import load_repo_token
from app.services.code_service_builds import (
    BUILD_CHECK_CONTEXT_DESCRIPTIONS,
    emit_build_event,
    failed_check_names,
    log_relative_path,
    resolve_log_path,
    transition,
)
from app.services.security_gate import (
    GateOutcome,
    evaluate_for_application,
    exception_audit,
    record_findings,
)
from app.services.task_events import EventType, publish_events
from jb_one_worker.build_runtime import BuildResources, open_build_resources
from jb_one_worker.concurrency import release, running_count, try_acquire

logger = get_logger(__name__)

INTERNAL_ERROR = "INTERNAL_ERROR"
PUSH = "push"  # 合併後的正式 image 推到 registry（P4-f #54）
REPO_NOT_READY = "REPO_NOT_READY"
SANDBOX_UNAVAILABLE = "SANDBOX_UNAVAILABLE"


async def run_build(build_id: uuid.UUID) -> str:
    async with open_build_resources() as resources:
        return await BuildRunner(resources).run(build_id)


class BuildLog:
    """建置日誌：逐行寫檔（加時間、遮秘密），超過上限只留一行說明。寫檔失敗不影響建置。"""

    def __init__(self, path: Path | None, max_bytes: int) -> None:
        self._max = max_bytes
        self._written = 0
        self._truncated = False
        self._handle: IO[str] | None = None
        if path is not None:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                self._handle = path.open("a", encoding="utf-8")
            except OSError:
                logger.warning("build_log_open_failed", path=str(path), exc_info=True)

    def write(self, line: str) -> None:
        if self._handle is None or self._truncated:
            return
        text = f"{datetime.now(UTC).strftime('%H:%M:%S')} {redact_secrets(line)}\n"
        size = len(text.encode("utf-8"))
        try:
            if self._written + size > self._max:
                self._handle.write(f"…日誌超過 {self._max // 1024} KB，之後的內容不再記錄\n")
                self._truncated = True
            else:
                self._handle.write(text)
                self._written += size
            self._handle.flush()
        except OSError:
            logger.warning("build_log_write_failed", exc_info=True)
            self.close()

    def close(self) -> None:
        if self._handle is not None:
            try:
                self._handle.close()
            finally:
                self._handle = None


class BuildRunner:
    def __init__(self, resources: BuildResources) -> None:
        self._res = resources

    # ---- 共用 ----

    async def _commit(self, session: AsyncSession, events: list[TaskEvent]) -> None:
        await session.commit()
        await publish_events(self._res.redis, events)

    async def _report(
        self,
        git: GitClient | None,
        repo: str | None,
        build: CodeServiceBuild,
        service: CodeService,
        state: StatusState,
        log: BuildLog,
    ) -> None:
        """回報 Gitea 狀態檢查；失敗只記日誌（不影響建置結果）。"""
        if git is None or repo is None:
            return
        description = f"{service.name}：{BUILD_CHECK_CONTEXT_DESCRIPTIONS[state]}"
        if state == "failure":
            failed = failed_check_names(build.checks)
            if failed:
                description += f"（{'、'.join(failed)}）"
        try:
            await git.set_status(
                repo,
                build.git_commit,
                state,
                context=self._res.settings.gitea_required_status_context,
                description=description[:140],
            )
        except GitError as exc:
            log.write(f"回報 Gitea 狀態檢查失敗：{exc.message}")
            logger.warning("build_status_report_failed", build_id=str(build.id), code=exc.code)

    # ---- 名額 ----

    async def _acquire(self, build: CodeServiceBuild) -> bool:
        return await try_acquire(
            self._res.redis,
            self._res.running_key,
            build.id,
            limit=self._res.settings.sandbox_max_concurrent_builds,
            ttl_seconds=self._res.slot_ttl_seconds,
        )

    # ---- 主流程 ----

    async def run(self, build_id: uuid.UUID) -> str:
        factory = self._res.session_factory
        async with factory() as session:
            build = await session.get(CodeServiceBuild, build_id, with_for_update=True)
            if build is None:
                logger.warning("build_missing", build_id=str(build_id))
                return "missing"
            if build.status != "queued":
                logger.info("build_skipped", build_id=str(build_id), status=build.status)
                return "skipped"
            if not await self._acquire(build):
                await self._res.redis.zadd(
                    self._res.waiting_key, {str(build.id): build.created_at.timestamp()}, nx=True
                )
                await session.commit()
                logger.info("build_deferred", build_id=str(build_id))
                return "queued"
            await self._res.redis.zrem(self._res.waiting_key, str(build.id))
            try:
                return await self._execute(session, build)
            finally:
                await release_and_dispatch(self._res, build.id)

    async def _execute(self, session: AsyncSession, build: CodeServiceBuild) -> str:
        service = await session.get(CodeService, build.service_id)
        application = (
            await session.get(Application, service.application_id) if service is not None else None
        )
        if service is None or application is None:  # FK CASCADE 保證存在；防禦用
            logger.error("build_orphaned", build_id=str(build.id))
            return "missing"
        build_id, service_id, application_id = build.id, service.id, application.id
        relative = log_relative_path(service.id, build.id)
        build.log_path = relative
        log = BuildLog(
            resolve_log_path(self._res.settings.build_log_root, relative),
            self._res.settings.build_log_max_bytes,
        )
        git: GitClient | None = None
        repo = application.gitea_repo
        started = time.monotonic()
        try:
            transition(build, "building")
            build.started_at = datetime.now(UTC)
            started_event = await emit_build_event(
                session, build, service, application, "build.started"
            )
            await self._commit(session, [started_event])
            log.write(
                f"開始建置 {service.name}（{build.trigger}，第 {build.attempt} 次）"
                f" {build.git_branch}@{build.git_commit[:12]}"
            )
            token = await load_repo_token(session, self._res.cipher, application.id)
            if repo is None or token is None:
                return await self._finish(
                    session,
                    build,
                    service,
                    application,
                    log,
                    None,
                    started,
                    error=(REPO_NOT_READY, "應用 repo 還沒建立完成，無法取得程式碼"),
                    checks=[CheckResult(BUILD, "failed", "應用 repo 還沒建立完成")],
                )
            git = self._res.git_factory(token)
            await self._report(git, repo, build, service, "pending", log)
            runner = self._res.runner_factory(git, log.write)
            return await self._build_and_check(
                session, build, service, application, log, git, repo, runner, started
            )
        except Exception as exc:
            logger.exception("build_unexpected_error", build_id=str(build_id))
            # rollback 會讓 session 裡所有物件過期（含 service、application），全部重新讀，
            # 不然下面讀屬性會在 AsyncSession 丟 MissingGreenlet，建置就會卡在 building
            await session.rollback()
            fresh = await session.get(CodeServiceBuild, build_id, populate_existing=True)
            fresh_service = await session.get(CodeService, service_id, populate_existing=True)
            fresh_app = await session.get(Application, application_id, populate_existing=True)
            if fresh is None or fresh_service is None or fresh_app is None:
                return "missing"
            if fresh.status in ("passed", "failed"):
                return fresh.status
            if fresh.status == "queued":
                transition(fresh, "building")
            log.write(f"未預期的錯誤：{type(exc).__name__}")
            return await self._finish(
                session,
                fresh,
                fresh_service,
                fresh_app,
                log,
                git,
                started,
                error=(INTERNAL_ERROR, f"建置時發生未預期的錯誤（{type(exc).__name__}）"),
                checks=[],
                state="error",
            )
        finally:
            log.close()
            if git is not None:
                try:
                    await git.aclose()
                except Exception:
                    logger.warning("build_git_close_failed", exc_info=True)

    async def _build_and_check(
        self,
        session: AsyncSession,
        build: CodeServiceBuild,
        service: CodeService,
        application: Application,
        log: BuildLog,
        git: GitClient,
        repo: str,
        runner: SandboxRunner,
        started: float,
    ) -> str:
        spec = ServiceSpec(
            name=service.name,
            kind=service.kind,  # type: ignore[arg-type]
            directory=service.name,
            attempt=build.attempt,
            build_id=str(build.id),
        )
        image: BuiltImage | None = None
        try:
            try:
                image = await runner.build(repo, build.git_commit, spec)
            except SandboxError as exc:
                failed = CheckResult(BUILD, "failed", exc.message, exc.details)
                return await self._finish(
                    session,
                    build,
                    service,
                    application,
                    log,
                    git,
                    started,
                    error=(exc.code, exc.message),
                    checks=[failed],
                    state="error" if isinstance(exc, SandboxUnavailableError) else "failure",
                )
            build.image_digest = image.digest
            transition(build, "checking")
            built = CheckResult(BUILD, "passed", f"image 建置完成（{image.digest[:19]}）")
            events = [await self._record_check(session, build, service, application, built)]
            await self._commit(session, events)
            if build.trigger == "merge":
                return await self._scan_and_push(
                    session, build, service, application, log, git, runner, image, spec, started
                )
            try:
                results = await runner.run_checks(image, spec)
            except SandboxError as exc:
                return await self._finish(
                    session,
                    build,
                    service,
                    application,
                    log,
                    git,
                    started,
                    error=(exc.code, exc.message),
                    checks=[CheckResult("checks", "failed", exc.message, exc.details)],
                    state="error" if isinstance(exc, SandboxUnavailableError) else "failure",
                )
            gate = await self._security_scan(
                session, build, service, application, log, runner, image, spec, SECURITY_CHECKS
            )
            platform = self._scan_platform_error(gate)
            return await self._finish(
                session,
                build,
                service,
                application,
                log,
                git,
                started,
                checks=[*results, *gate.results],
                error=platform,
                state="error" if platform is not None else None,
            )
        finally:
            if image is not None:
                try:
                    await runner.release(image)
                except Exception:
                    logger.warning("build_release_failed", build_id=str(build.id), exc_info=True)

    # ---- 資安掃描（P5-c #74）----

    async def _security_scan(
        self,
        session: AsyncSession,
        build: CodeServiceBuild,
        service: CodeService,
        application: Application,
        log: BuildLog,
        runner: SandboxRunner,
        image: BuiltImage,
        spec: ServiceSpec,
        tools: tuple[str, ...],
    ) -> GateOutcome:
        """跑掃描、依門檻與例外判定，finding 與「例外放行」稽核加進 session（`_finish` commit）。"""
        try:
            raw = await runner.scan(image, spec, tools=tools)
        except SandboxError as exc:
            log.write(f"資安掃描無法執行：{exc.message}")
            raw = [CheckResult(tool, "error", exc.message, exc.details) for tool in tools]
        gate = await evaluate_for_application(session, application.id, raw)
        stored = record_findings(session, build.id, gate)
        audit = exception_audit(build, service, application, gate)
        if audit is not None:
            session.add(audit)
        log.write(
            f"資安掃描：門檻 {gate.threshold}，{stored} 項發現，{gate.blocking_count} 項擋下，"
            f"{len(gate.applied_exceptions)} 筆例外放行"
        )
        return gate

    @staticmethod
    def _scan_platform_error(gate: GateOutcome) -> tuple[str, str] | None:
        """掃描本身無法執行（平台問題，修程式碼沒用）時的失敗原因；掃描有跑完回 None。"""
        stale = gate.db_stale
        if stale is not None:
            return ErrorCode.SECURITY_DB_STALE, stale.summary
        errors = gate.errors
        if errors:
            names = "、".join(f"{r.name}（{r.summary}）" for r in errors)
            return SANDBOX_UNAVAILABLE, f"資安掃描無法執行：{names}"
        return None

    async def _scan_and_push(
        self,
        session: AsyncSession,
        build: CodeServiceBuild,
        service: CodeService,
        application: Application,
        log: BuildLog,
        git: GitClient,
        runner: SandboxRunner,
        image: BuiltImage,
        spec: ServiceSpec,
        started: float,
    ) -> str:
        """合併後的正式 image：push **之前**先跑 trivy_image，沒過就不推送。"""
        gate = await self._security_scan(
            session, build, service, application, log, runner, image, spec, (TRIVY_IMAGE,)
        )
        platform = self._scan_platform_error(gate)
        if platform is not None or gate.blocked:
            error = platform or (
                ErrorCode.SECURITY_GATE_BLOCKED,
                f"正式 image 的弱點掃描未通過（{gate.blocking_count} 項達到門檻 "
                f"{gate.threshold.upper()} 以上），沒有推送到 registry",
            )
            return await self._finish(
                session,
                build,
                service,
                application,
                log,
                git,
                started,
                checks=gate.results,
                error=error,
                state="error" if platform is not None else "failure",
            )
        events = [
            await self._record_check(session, build, service, application, result)
            for result in gate.results
        ]
        for result in gate.results:
            log.write(f"檢查 {result.name}：{result.status}（{result.summary}）")
        await self._commit(session, events)
        return await self._push_release(
            session, build, service, application, log, git, runner, image, started
        )

    async def _push_release(
        self,
        session: AsyncSession,
        build: CodeServiceBuild,
        service: CodeService,
        application: Application,
        log: BuildLog,
        git: GitClient,
        runner: SandboxRunner,
        image: BuiltImage,
        started: float,
    ) -> str:
        """合併後的正式 image：推到內部 registry（不跑品質檢查）。"""
        s = self._res.settings
        repository = (
            f"{s.code_service_registry}/{s.code_service_repository_prefix}/"
            f"{application.code}/{service.name}"
        )
        try:
            reference = await runner.push(image, repository)
        except SandboxError as exc:
            return await self._finish(
                session,
                build,
                service,
                application,
                log,
                git,
                started,
                error=(exc.code, exc.message),
                checks=[CheckResult(PUSH, "failed", exc.message, exc.details)],
                state="error",
            )
        build.image_digest = reference.rpartition("@")[2]
        pushed = CheckResult(
            PUSH, "passed", f"已推送到內部 registry（{build.image_digest[:19]}）", (reference,)
        )
        return await self._finish(
            session, build, service, application, log, git, started, checks=[pushed]
        )

    async def _record_check(
        self,
        session: AsyncSession,
        build: CodeServiceBuild,
        service: CodeService,
        application: Application,
        result: CheckResult,
    ) -> TaskEvent:
        check = result.to_dict()
        build.checks = [*build.checks, check]  # 指定新 list，JSONB 才會被偵測為已修改
        return await emit_build_event(
            session, build, service, application, "build.check", check=check
        )

    async def _finish(
        self,
        session: AsyncSession,
        build: CodeServiceBuild,
        service: CodeService,
        application: Application,
        log: BuildLog,
        git: GitClient | None,
        started: float,
        *,
        checks: list[CheckResult],
        error: tuple[str, str] | None = None,
        state: StatusState | None = None,
    ) -> str:
        events: list[TaskEvent] = []
        for result in checks:
            events.append(await self._record_check(session, build, service, application, result))
            log.write(f"檢查 {result.name}：{result.status}（{result.summary}）")
        failed = failed_check_names(build.checks)
        passed = error is None and not failed
        gitea_state: StatusState
        if passed:
            status, event_type, gitea_state = "passed", "build.completed", "success"
        else:
            status, event_type, gitea_state = "failed", "build.failed", state or "failure"
            code, message = error or ("CHECKS_FAILED", f"品質檢查未通過：{'、'.join(failed)}")
            build.error_code = code
            build.error_message = message
        transition(build, status)
        build.finished_at = datetime.now(UTC)
        build.duration_ms = int((time.monotonic() - started) * 1000)
        final_type: EventType = event_type  # type: ignore[assignment]
        events.append(await emit_build_event(session, build, service, application, final_type))
        await self._commit(session, events)
        log.write(
            f"建置結束：{status}（{build.duration_ms} ms）"
            + ("" if passed else f"；{build.error_message}")
        )
        await self._report(git, application.gitea_repo, build, service, gitea_state, log)
        logger.info(
            "build_finished",
            build_id=str(build.id),
            service=service.name,
            status=status,
            failed_checks=failed,
        )
        return status


async def release_and_dispatch(resources: BuildResources, build_id: uuid.UUID | None) -> list[str]:
    """釋放名額（`build_id` 為 None 時只派送），照建立時間把等待中的建置交給 Celery。

    回傳派送出去的建置 id。
    """
    redis = resources.redis
    if build_id is not None:
        await release(redis, resources.running_key, build_id)
    free = resources.settings.sandbox_max_concurrent_builds - await running_count(
        redis, resources.running_key
    )
    if free <= 0:
        return []
    popped: list[Any] = await redis.zpopmin(resources.waiting_key, free)
    from jb_one_worker.build_tasks import enqueue_build

    dispatched: list[str] = []
    for member, _score in popped:
        try:
            enqueue_build(uuid.UUID(str(member)))
            dispatched.append(str(member))
        except Exception:
            logger.exception("build_dispatch_failed", build_id=str(member))
            await redis.zadd(resources.waiting_key, {str(member): time.time()}, nx=True)
    return dispatched
