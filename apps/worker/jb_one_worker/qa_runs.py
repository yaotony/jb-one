"""執行一次 QA（P5-b1 #75）：在一般 worker 執行，只用 HTTP 呼叫 runtime 的 QA 內部介面
（不需要 Docker）。

流程：

1. 鎖住 `qa_runs`（不是 queued 就略過）→ `running`、版本 `qa_status=running`、SSE `qa.started`。
2. 依版本的 DSL 產生案例（`jb_one_agents.agents.qa.generate_platform_cases`，不呼叫模型）＋
   程式碼服務的 unit 案例（引用最近一次通過的建置，不重跑），寫進 `test_cases`
   （同一版同一個 fingerprint 沿用）。
3. `prepare`：重建 `app_<code>_qa`、登記身分夾具（`generate_fixtures`）。
4. 依序執行案例：每個案例逾時 `QA_CASE_TIMEOUT_SECONDS`、整次 `QA_RUN_TIMEOUT_SECONDS`、最多
   `QA_MAX_CASES` 個（超過的標 skipped）；**每個案例之前、以及每次呼叫 execute 之前檢查取消**，
   取消後不再呼叫 runtime（也不呼叫 teardown，QA schema 留到下一次 prepare 重建）。
   每個結果寫 `test_results`，每 `CASE_EVENT_BATCH` 筆推一次 `qa.case.completed`。
5. `teardown`（取消時不呼叫）。
6. 結果：有案例 failed／error → `failed`；全部通過（或 skipped）→ `passed`；runtime 不可用、prepare
   失敗、整次逾時 → `error`（平台問題，不算應用失敗）。版本的 `qa_status`：passed／failed，error 與
   cancelled 回到 `not_run`。SSE `qa.completed`。
   稽核、站內通知與平台事件（`app.services.qa_events`）和狀態同一個交易。

完整日誌寫到 `QA_LOG_ROOT/<application_id>/<qa_run_id>.log`，逐行加時間、遮罩秘密。
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from jb_one_dsl import DslValidationError, load_dsl
from pydantic import ValidationError
from sqlalchemy import select

from app.core.config import QaSettings, load_qa_settings
from app.core.logging import get_logger
from app.models import (
    Application,
    AppVersion,
    CodeService,
    CodeServiceBuild,
    QaRun,
    TestCase,
    TestResult,
)
from app.schemas.common import ErrorCode
from app.services.log_sanitizer import scrub_secrets
from app.services.qa_events import record_qa_completion
from app.services.qa_runs import build_summary
from app.services.task_events import EventType, publish_events, record_event
from jb_one_agents.agents.qa import (
    CaseOutcome,
    TestCaseSpec,
    generate_fixtures,
    generate_platform_cases,
    generate_unit_cases,
    run_case,
)
from jb_one_agents.agents.qa.executor import ResultStatus
from jb_one_runtime.contracts import (
    QA_EXECUTE_PATH_TEMPLATE,
    QA_PREPARE_PATH_TEMPLATE,
    QA_TEARDOWN_PATH_TEMPLATE,
    QaExecuteRequest,
    QaFixtures,
    QaPrepareRequest,
    synthetic_department_id,
    synthetic_user_id,
)
from jb_one_worker.deploy_runtime import DeployResources, open_deploy_resources

logger = get_logger(__name__)

CASE_EVENT_BATCH = 10
MESSAGE_LIMIT = 2000
EXCERPT_LIMIT = 4000
QA_RUN_TIMEOUT = "QA_RUN_TIMEOUT"
_TERMINAL = ("passed", "failed", "cancelled", "error")
_CHECK_STATUSES: dict[str, ResultStatus] = {
    "passed": "passed",
    "failed": "failed",
    "skipped": "skipped",
    "error": "error",
}
_STATUS_LABELS = {"passed": "通過", "failed": "沒有通過", "skipped": "略過", "error": "無法執行"}

CancelCheck = Callable[[], Awaitable[bool]]


class QaEnvironmentError(Exception):
    """runtime 的 QA 內部介面無法使用（連線失敗、回傳錯誤）：平台問題，結果是 error。"""


class QaCancelledError(Exception):
    """執行已被取消：不再呼叫 runtime（每次呼叫 execute 之前檢查）。"""


# ---- 設定（測試可以換掉） ----


CaseExecutor = Callable[[TestCaseSpec], Awaitable[CaseOutcome]]


@dataclass
class _Overrides:
    settings: QaSettings | None = None
    case_executor: CaseExecutor | None = None


_overrides = _Overrides()


@contextmanager
def override_qa_settings(
    settings: QaSettings | None, *, case_executor: CaseExecutor | None = None
) -> Iterator[None]:
    """測試用：換掉 QA 設定；`case_executor` 給了就不呼叫 runtime（不 prepare、不 teardown），
    每個案例改由它決定結果（給只關心流程、不關心案例內容的測試用，例如生成流程）。"""
    previous = _Overrides(_overrides.settings, _overrides.case_executor)
    _overrides.settings = settings
    _overrides.case_executor = case_executor
    try:
        yield
    finally:
        _overrides.settings = previous.settings
        _overrides.case_executor = previous.case_executor


def qa_settings() -> QaSettings:
    return _overrides.settings or load_qa_settings()


# ---- 結果 ----


@dataclass(frozen=True)
class QaRunResult:
    qa_run_id: uuid.UUID
    application_id: uuid.UUID
    app_version_id: uuid.UUID
    version: int
    status: str
    summary: dict[str, Any] = field(default_factory=dict)
    error_code: str | None = None
    error_message: str | None = None


def services_kinds(services: Mapping[str, Any] | None) -> dict[str, str]:
    """版本的 `services` → {服務名稱: kind}（沒寫 kind 的舊版本視為 api）。"""
    kinds: dict[str, str] = {}
    for name, entry in (services or {}).items():
        kind = entry.get("kind") if isinstance(entry, Mapping) else None
        kinds[str(name)] = str(kind or "api")
    return kinds


def _clip(text: str | None, limit: int) -> str | None:
    if text is None:
        return None
    cleaned = scrub_secrets(text)
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


class _LogFile:
    def __init__(self, path: Path | None) -> None:
        self._path = path
        if path is not None:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
            except OSError:
                logger.warning("qa_log_dir_unavailable", exc_info=True)
                self._path = None

    def write(self, message: str) -> None:
        if self._path is None:
            return
        line = f"{datetime.now(UTC).isoformat()} {scrub_secrets(message)}\n"
        try:
            with self._path.open("a", encoding="utf-8") as handle:
                handle.write(line)
        except OSError:
            logger.warning("qa_log_write_failed", exc_info=True)


class _HttpCaseRunner:
    """`jb_one_agents.agents.qa.CaseRunner` 的實作：呼叫 runtime 的 `execute`，unit 讀建置結果。"""

    def __init__(self, executor: QaExecutor, client: httpx.AsyncClient) -> None:
        self._executor = executor
        self._client = client

    async def request(self, user_key: str, method: str, path: str, body: Any) -> tuple[int, Any]:
        if await self._executor.cancelled():
            raise QaCancelledError
        payload = QaExecuteRequest.model_validate(
            {"user_key": user_key, "method": method, "path": path, "body": body}
        )
        data = await self._executor.call_runtime(
            self._client, QA_EXECUTE_PATH_TEMPLATE, payload.model_dump(mode="json")
        )
        return int(data["status_code"]), data.get("body")

    async def build_check(self, service: str, check: str) -> tuple[ResultStatus, str]:
        return await self._executor.build_check(service, check)

    def user_id(self, key: str) -> str:
        return str(synthetic_user_id(self._executor.run_id, key))

    def department_id(self, key: str) -> str:
        return str(synthetic_department_id(self._executor.run_id, key))


class QaExecutor:
    def __init__(
        self,
        resources: DeployResources,
        settings: QaSettings,
        run_id: uuid.UUID,
        cancel_check: CancelCheck | None = None,
    ) -> None:
        self._res = resources
        self._settings = settings
        self.run_id = run_id
        self._cancel_check = cancel_check
        self._log = _LogFile(None)
        self._application: Application | None = None
        self._version: AppVersion | None = None
        self._task_id: uuid.UUID | None = None
        self._pending_events: list[dict[str, Any]] = []

    # ---- 共用 ----

    @property
    def application(self) -> Application:
        assert self._application is not None  # noqa: S101 - start 之後一定有
        return self._application

    @property
    def version(self) -> AppVersion:
        assert self._version is not None  # noqa: S101
        return self._version

    async def _emit(self, event_type: EventType, payload: dict[str, Any]) -> None:
        async with self._res.session_factory() as session:
            event = await record_event(
                session,
                task_id=self._task_id,
                project_id=self.application.project_id,
                event_type=event_type,
                payload=payload,
            )
            await session.commit()
        await publish_events(self._res.redis, [event])

    def _headers(self) -> dict[str, str]:
        secret = self._res.settings.runtime_internal_secret.get_secret_value()
        return {"Authorization": f"Bearer {secret}"}

    async def call_runtime(
        self, client: httpx.AsyncClient, template: str, body: dict[str, Any] | None
    ) -> dict[str, Any]:
        path = template.format(code=self.application.code)
        try:
            response = await client.post(path, json=body, headers=self._headers())
        except httpx.HTTPError as exc:
            raise QaEnvironmentError(f"無法連線到應用執行服務（{type(exc).__name__}）") from None
        if response.status_code != 200:
            code = f"HTTP_{response.status_code}"
            message = ""
            try:
                error = response.json()["error"]
                code, message = str(error["code"]), str(error.get("message") or "")
            except (ValueError, KeyError, TypeError):
                pass
            raise QaEnvironmentError(
                f"QA 內部介面回傳錯誤（HTTP {response.status_code}，{code}）{message}"
            )
        try:
            data = response.json()["data"]
        except (ValueError, KeyError, TypeError):
            raise QaEnvironmentError("QA 內部介面回應的格式不正確") from None
        if not isinstance(data, dict):
            raise QaEnvironmentError("QA 內部介面回應的格式不正確")
        return data

    # ---- 1. 開始 ----

    async def _start(self) -> str | None:
        """queued → running；回傳 None 表示開始了，否則回傳目前狀態（略過）。"""
        async with self._res.session_factory() as session:
            run = await session.get(QaRun, self.run_id, with_for_update=True)
            if run is None:
                return "missing"
            if run.status != "queued":
                return run.status
            application = await session.get(Application, run.application_id)
            version = await session.get(AppVersion, run.app_version_id, with_for_update=True)
            assert application is not None and version is not None  # noqa: S101 - FK
            run.status = "running"
            run.started_at = datetime.now(UTC)
            run.log_path = f"{application.id}/{run.id}.log"
            version.qa_status = "running"
            self._task_id = run.task_id
            event = await record_event(
                session,
                task_id=run.task_id,
                project_id=application.project_id,
                event_type="qa.started",
                payload={
                    "qa_run_id": run.id,
                    "application_id": application.id,
                    "app_version_id": version.id,
                    "version": version.version,
                    "status": "running",
                    "task_id": run.task_id,
                },
            )
            await session.commit()
            await session.refresh(application)
            await session.refresh(version)
            self._application, self._version = application, version
            log_path = Path(self._settings.qa_log_root) / str(application.id) / f"{run.id}.log"
        await publish_events(self._res.redis, [event])
        self._log = _LogFile(log_path)
        self._log.write(
            f"QA 開始：應用 {application.code} v{version.version}（qa_run {self.run_id}）"
        )
        return None

    # ---- 2. 案例 ----

    def _specs(self) -> list[TestCaseSpec]:
        dsl = load_dsl(self.version.dsl)
        return [
            *generate_platform_cases(dsl),
            *generate_unit_cases(services_kinds(self.version.services)),
        ]

    async def _persist_cases(self, specs: list[TestCaseSpec]) -> list[uuid.UUID]:
        """寫進 `test_cases`（同一版同一個 fingerprint 沿用既有的列），回傳依序的 id。"""
        async with self._res.session_factory() as session:
            existing = {
                case.fingerprint: case
                for case in await session.scalars(
                    select(TestCase).where(TestCase.app_version_id == self.version.id)
                )
            }
            base = datetime.now(UTC)
            ids: list[uuid.UUID] = []
            for index, spec in enumerate(specs):
                payload = spec.to_json()
                case = existing.get(spec.fingerprint)
                if case is None:
                    case = TestCase(
                        id=uuid.uuid4(),
                        application_id=self.application.id,
                        app_version_id=self.version.id,
                        type=spec.type,
                        source="platform",
                        title=spec.title[:300],
                        steps=payload["steps"],
                        expected=payload["expected"],
                        fingerprint=spec.fingerprint,
                        # 同一個交易的 now() 都一樣：明確給遞增的時間，列表才會照產生的順序
                        created_at=base + timedelta(microseconds=index),
                    )
                    session.add(case)
                    existing[spec.fingerprint] = case
                ids.append(case.id)
            await session.commit()
        return ids

    # ---- 4. 執行 ----

    async def cancelled(self) -> bool:
        async with self._res.session_factory() as session:
            status = await session.scalar(select(QaRun.status).where(QaRun.id == self.run_id))
        if status != "running":
            return True
        return self._cancel_check is not None and await self._cancel_check()

    async def build_check(self, service: str, check: str) -> tuple[ResultStatus, str]:
        """程式碼服務最近一次通過的建置裡這項檢查的結果（優先用版本記錄的 build_id）。"""
        async with self._res.session_factory() as session:
            row = await session.scalar(
                select(CodeService).where(
                    CodeService.application_id == self.application.id, CodeService.name == service
                )
            )
            if row is None:
                return "failed", f"找不到程式碼服務「{service}」"
            build: CodeServiceBuild | None = None
            entry = (self.version.services or {}).get(service)
            preferred = entry.get("build_id") if isinstance(entry, Mapping) else None
            if preferred:
                try:
                    candidate = await session.get(CodeServiceBuild, uuid.UUID(str(preferred)))
                except ValueError:
                    candidate = None
                if (
                    candidate is not None
                    and candidate.service_id == row.id
                    and candidate.status == "passed"
                ):
                    build = candidate
            if build is None:
                build = await session.scalar(
                    select(CodeServiceBuild)
                    .where(
                        CodeServiceBuild.service_id == row.id, CodeServiceBuild.status == "passed"
                    )
                    .order_by(
                        CodeServiceBuild.finished_at.desc().nulls_last(),
                        CodeServiceBuild.created_at.desc(),
                    )
                    .limit(1)
                )
        if build is None:
            return "failed", f"程式碼服務「{service}」還沒有通過的建置"
        item = next((c for c in build.checks or [] if c.get("name") == check), None)
        reference = f"引用建置 {build.id}（commit {build.git_commit[:8]}）"
        if item is None:
            return "skipped", f"{reference} 沒有 {check} 的結果"
        status = _CHECK_STATUSES.get(str(item.get("status")), "error")
        summary = str(item.get("summary") or "")
        label = _STATUS_LABELS[status]
        return status, f"{reference}：{check} {label}" + (f"（{summary}）" if summary else "")

    async def _record(self, case_id: uuid.UUID, spec: TestCaseSpec, outcome: CaseOutcome) -> None:
        async with self._res.session_factory() as session:
            session.add(
                TestResult(
                    qa_run_id=self.run_id,
                    test_case_id=case_id,
                    status=outcome.status,
                    duration_ms=outcome.duration_ms,
                    message=_clip(outcome.message, MESSAGE_LIMIT),
                    log_excerpt=_clip(outcome.excerpt, EXCERPT_LIMIT),
                )
            )
            await session.commit()
        for line in outcome.log:
            self._log.write(f"  {line}")
        self._log.write(
            f"[{outcome.status}] {spec.title}" + (f"：{outcome.message}" if outcome.message else "")
        )
        self._pending_events.append(
            {
                "test_case_id": str(case_id),
                "title": spec.title,
                "type": spec.type,
                "status": outcome.status,
            }
        )

    async def _flush_events(self, completed: int, total: int, *, force: bool = False) -> None:
        if not self._pending_events or (len(self._pending_events) < CASE_EVENT_BATCH and not force):
            return
        batch, self._pending_events = self._pending_events, []
        await self._emit(
            "qa.case.completed",
            {"qa_run_id": self.run_id, "completed": completed, "total": total, "results": batch},
        )

    # ---- 6. 結束 ----

    async def _finish(
        self,
        results: list[tuple[str, str, str]],
        *,
        status: str,
        error_code: str | None,
        error_message: str | None,
    ) -> QaRunResult:
        summary = build_summary(results)
        async with self._res.session_factory() as session:
            run = await session.get(
                QaRun, self.run_id, with_for_update=True, populate_existing=True
            )
            version = await session.get(
                AppVersion, self.version.id, with_for_update=True, populate_existing=True
            )
            assert run is not None and version is not None  # noqa: S101
            if run.status == "cancelled":
                # 使用者取消（API 已改狀態與 qa_status）：只補上已執行的結果
                status, error_code, error_message = "cancelled", None, run.error_message
            else:
                run.status = status
                run.error_code = error_code
                run.error_message = error_message
                run.completed_at = datetime.now(UTC)
            run.summary = summary
            if version.qa_status == "running":
                version.qa_status = status if status in ("passed", "failed") else "not_run"
            await record_qa_completion(session, run, self.application, version)
            event = await record_event(
                session,
                task_id=run.task_id,
                project_id=self.application.project_id,
                event_type="qa.completed",
                payload={
                    "qa_run_id": run.id,
                    "application_id": self.application.id,
                    "app_version_id": version.id,
                    "version": version.version,
                    "status": status,
                    "summary": summary,
                    "error_code": error_code,
                },
            )
            await session.commit()
        await publish_events(self._res.redis, [event])
        self._log.write(
            f"QA 結束：{status}（通過 {summary['passed']}/{summary['total']}）"
            + (f"；{error_message}" if error_message else "")
        )
        logger.info(
            "qa_run_finished",
            qa_run_id=str(self.run_id),
            status=status,
            total=summary["total"],
            failed=summary["failed"],
        )
        return QaRunResult(
            qa_run_id=self.run_id,
            application_id=self.application.id,
            app_version_id=self.version.id,
            version=self.version.version,
            status=status,
            summary=summary,
            error_code=error_code,
            error_message=error_message,
        )

    async def _fail_before_cases(self, code: str, message: str) -> QaRunResult:
        self._log.write(f"錯誤：{message}")
        return await self._finish([], status="error", error_code=code, error_message=message)

    async def _run_with_executor(
        self, specs: list[TestCaseSpec], case_ids: list[uuid.UUID], executor: CaseExecutor
    ) -> QaRunResult:
        """測試用（`override_qa_settings(case_executor=...)`）：不呼叫 runtime，其餘流程相同。"""
        results: list[tuple[str, str, str]] = []
        for spec, case_id in zip(specs, case_ids, strict=True):
            if await self.cancelled():
                return await self._finish(
                    results, status="cancelled", error_code=None, error_message="已取消"
                )
            outcome = await executor(spec)
            await self._record(case_id, spec, outcome)
            results.append((spec.type, spec.title, outcome.status))
            await self._flush_events(len(results), len(specs))
        await self._flush_events(len(results), len(specs), force=True)
        failed = any(status in ("failed", "error") for _, _, status in results)
        return await self._finish(
            results, status="failed" if failed else "passed", error_code=None, error_message=None
        )

    # ---- 主流程 ----

    async def run(self) -> QaRunResult | str:
        skipped = await self._start()
        if skipped is not None:
            logger.info("qa_run_skipped", qa_run_id=str(self.run_id), status=skipped)
            return skipped
        deadline = time.monotonic() + self._settings.qa_run_timeout_seconds
        try:
            specs = self._specs()
            fixtures = QaFixtures.model_validate(generate_fixtures(load_dsl(self.version.dsl)))
        except (DslValidationError, ValidationError) as exc:
            return await self._fail_before_cases(
                ErrorCode.QA_ENVIRONMENT_UNAVAILABLE,
                f"無法依這一版的應用定義產生測試（{type(exc).__name__}）",
            )
        case_ids = await self._persist_cases(specs)
        self._log.write(f"產生 {len(specs)} 個案例；夾具 {len(fixtures.users)} 位使用者")
        results: list[tuple[str, str, str]] = []
        if _overrides.case_executor is not None:
            return await self._run_with_executor(specs, case_ids, _overrides.case_executor)
        async with self._res.client_factory() as client:
            try:
                prepared = await self.call_runtime(
                    client,
                    QA_PREPARE_PATH_TEMPLATE,
                    QaPrepareRequest(
                        run_id=self.run_id, version_id=self.version.id, fixtures=fixtures
                    ).model_dump(mode="json"),
                )
            except QaEnvironmentError as exc:
                return await self._fail_before_cases(
                    ErrorCode.QA_ENVIRONMENT_UNAVAILABLE, f"QA 環境準備失敗：{exc}"
                )
            self._log.write(
                f"QA 環境已準備：{prepared.get('schema_name')}，{prepared.get('operations')} 個操作"
            )
            runner = _HttpCaseRunner(self, client)
            cancelled = False
            environment_error: str | None = None
            timed_out = False
            total = len(specs)
            for index, (spec, case_id) in enumerate(zip(specs, case_ids, strict=True)):
                if index >= self._settings.qa_max_cases:
                    outcome = CaseOutcome(
                        "skipped",
                        f"超過 QA_MAX_CASES（{self._settings.qa_max_cases}）上限，沒有執行",
                    )
                elif environment_error is not None or timed_out:
                    break
                else:
                    if await self.cancelled():
                        cancelled = True
                        self._log.write("收到取消，停止執行（不再呼叫 runtime）")
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        timed_out = True
                        break
                    timeout = min(self._settings.qa_case_timeout_seconds, remaining)
                    try:
                        outcome = await asyncio.wait_for(run_case(spec, runner), timeout=timeout)
                    except TimeoutError:
                        outcome = CaseOutcome("error", f"超過 {round(timeout)} 秒沒有完成")
                        if time.monotonic() >= deadline:
                            timed_out = True
                    except QaEnvironmentError as exc:
                        environment_error = str(exc)
                        outcome = CaseOutcome("error", f"QA 環境無法使用：{exc}")
                    except QaCancelledError:
                        cancelled = True
                        self._log.write("收到取消，停止執行（不再呼叫 runtime）")
                        break
                await self._record(case_id, spec, outcome)
                results.append((spec.type, spec.title, outcome.status))
                await self._flush_events(len(results), total)
            await self._flush_events(len(results), total, force=True)
            if not cancelled:
                try:
                    await self.call_runtime(client, QA_TEARDOWN_PATH_TEMPLATE, None)
                except QaEnvironmentError as exc:
                    self._log.write(f"刪除 QA 環境失敗（下一次 prepare 會重建）：{exc}")
        if cancelled:
            return await self._finish(
                results, status="cancelled", error_code=None, error_message="已取消"
            )
        if environment_error is not None:
            return await self._finish(
                results,
                status="error",
                error_code=ErrorCode.QA_ENVIRONMENT_UNAVAILABLE,
                error_message=environment_error,
            )
        if timed_out:
            return await self._finish(
                results,
                status="error",
                error_code=QA_RUN_TIMEOUT,
                error_message=(
                    f"整次 QA 超過 {round(self._settings.qa_run_timeout_seconds)} 秒，已停止"
                ),
            )
        failed = any(status in ("failed", "error") for _, _, status in results)
        return await self._finish(
            results, status="failed" if failed else "passed", error_code=None, error_message=None
        )


async def run_qa_run(
    qa_run_id: uuid.UUID, *, cancel_check: CancelCheck | None = None
) -> QaRunResult | str:
    """執行一次 QA；回傳結果，或略過時回傳目前狀態（不是 queued 的執行不重複執行）。"""
    settings = qa_settings()
    async with open_deploy_resources() as resources:
        executor = QaExecutor(resources, settings, qa_run_id, cancel_check)
        try:
            return await executor.run()
        except asyncio.CancelledError:
            # 階段逾時或任務被取消：執行不能停在 running，不然之後都會 409
            await asyncio.shield(_abort(resources, qa_run_id))
            raise
        except Exception:
            logger.exception("qa_run_crashed", qa_run_id=str(qa_run_id))
            await _abort(resources, qa_run_id, message="QA 執行時發生未預期的錯誤")
            return "error"


async def _abort(
    resources: DeployResources, qa_run_id: uuid.UUID, *, message: str = "QA 執行被中止"
) -> None:
    """還在 queued／running 的執行改成 error，版本的 qa_status 回到 not_run。"""
    async with resources.session_factory() as session:
        run = await session.get(QaRun, qa_run_id, with_for_update=True, populate_existing=True)
        if run is None or run.status not in ("queued", "running"):
            return
        run.status = "error"
        run.error_code = ErrorCode.QA_ENVIRONMENT_UNAVAILABLE
        run.error_message = message
        run.completed_at = datetime.now(UTC)
        version = await session.get(AppVersion, run.app_version_id, with_for_update=True)
        if version is not None and version.qa_status == "running":
            version.qa_status = "not_run"
        application = await session.get(Application, run.application_id)
        assert application is not None and version is not None  # noqa: S101 - FK
        await record_qa_completion(session, run, application, version)
        await session.commit()
    logger.warning("qa_run_aborted", qa_run_id=str(qa_run_id))


__all__ = [
    "QaEnvironmentError",
    "QaExecutor",
    "QaRunResult",
    "override_qa_settings",
    "run_qa_run",
    "services_kinds",
]
