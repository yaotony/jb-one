"""`app_release` 階段的 `AppReleaseRuntime`（jb_one_agents 的 port）資料庫實作（#86）。

在 `DbAgentRuntime` 之上加：

- `load_release_inputs`：四個 DSL 階段的片段與摘要、上一版測試 DSL、這一版 REQUIREMENTS.json 的 id。
- `create_version`：經 `app.services.app_versions.create_app_version` 驗證並建立 `validated` 版本；
  不帶 `services`，由 `create_app_version`（#54）沿用目前測試版本的 `services`、`git_commit_hash`
  （只改 DSL 不重新 build，之後部署不會把程式碼服務弄掉）。
- `dry_run`：呼叫 runtime 內部介面（`dry_run=True`）預覽結構變更，不套用。
- `reject_version`：破壞性變更時把這一版標成 `rejected`。
- `deploy`：建 `queued` 的部署，**在同一個 worker 程序內直接 `await run_deployment(...)`**
  （不排 Celery 再輪詢：一般 worker 只有一個並行名額時，自己等自己會卡死）。
  `DeploymentRunner`／`run_deployment` 不改，#54 掛上去的步驟會自動生效。
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
from pydantic import ValidationError
from sqlalchemy import func, select

from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import AgentTask, AppVersion, Deployment
from app.schemas.common import ErrorCode
from app.services.deployments import prepare_test_deployment
from app.services.task_events import publish_events
from jb_one_agents.agents import AgentError
from jb_one_agents.agents.generation.release import (
    AppReleaseInputs,
    DeployOutcome,
    DryRunOutcome,
)
from jb_one_agents.orchestrator import GENERATION_STAGE_KEYS
from jb_one_runtime.contracts import DEPLOYMENTS_PATH, DeployRequest, DeployResult
from jb_one_worker.agent_runtime import DbAgentRuntime
from jb_one_worker.deploy_runtime import open_deploy_resources
from jb_one_worker.deploys import run_deployment

logger = get_logger(__name__)
_IN_PROGRESS = ("queued", "running")


def _entry(level: str, event: str, message: str, **extra: Any) -> dict[str, Any]:
    return {
        "at": datetime.now(UTC).isoformat(),
        "level": level,
        "event": event,
        "message": message,
        **extra,
    }


def _dsl_invalid(exc: AppError) -> AgentError:
    paths = "；".join(
        f"{d.get('path')}：{d.get('message')}" for d in exc.details[:5] if isinstance(d, dict)
    )
    return AgentError("AI_DSL_INVALID", f"應用定義沒有通過驗證：{paths or exc.message}")


class DbAppReleaseRuntime(DbAgentRuntime):
    # ---- 輸入 ----

    async def load_release_inputs(self) -> AppReleaseInputs:
        async with self._res.session_factory() as session:
            application = await self._application(session)
            specs = await self._gate_documents(session)
            results = await self._stage_results(session)
            versions = await session.scalar(
                select(func.count())
                .select_from(AppVersion)
                .where(AppVersion.application_id == application.id)
            )
            structured = next((s for s in specs if s.document_type == "structured"), None)
            previous = (
                None
                if application.test_version_id is None
                else await session.get(AppVersion, application.test_version_id)
            )
            return AppReleaseInputs(
                application_id=application.id,
                app_code=application.code,
                first_generation=not versions,
                fragments={
                    stage: dict(results[stage]["dsl_fragment"])
                    for stage in GENERATION_STAGE_KEYS
                    if isinstance(results.get(stage, {}).get("dsl_fragment"), dict)
                },
                summaries={
                    stage: str(results[stage].get("summary") or "")
                    for stage in GENERATION_STAGE_KEYS
                    if stage in results
                },
                previous_dsl=None if previous is None else dict(previous.dsl),
                source_specification_id=None if structured is None else structured.id,
                documents_version=None if structured is None else structured.version,
            )

    # ---- 建立版本 ----

    async def create_version(
        self, dsl: dict[str, Any], *, change_summary: str, app_name: str | None
    ) -> tuple[uuid.UUID, int]:
        from app.services.app_versions import create_app_version

        await self._check_cancelled()
        async with self._res.session_factory() as session:
            parent = await session.get(AgentTask, self._task.parent_task_id)
            assert parent is not None  # noqa: S101 - 子任務一定有父任務
            application = await self._application(session)
            structured = next(
                (s for s in await self._gate_documents(session) if s.document_type == "structured"),
                None,
            )
            try:
                version = await create_app_version(
                    session,
                    application.id,
                    dsl,
                    created_by=parent.created_by,
                    change_summary=change_summary,
                    source_task_id=parent.id,
                    source_specification_id=None if structured is None else structured.id,
                )
            except AppError as exc:
                await session.rollback()
                raise _dsl_invalid(exc) from None
            if app_name:
                application.name = app_name[:200]
            version_id, number = version.id, version.version
            await session.commit()
        await self.log("tool", tool="create_app_version", version=number)
        return version_id, number

    # ---- dry-run／退回 ----

    async def dry_run(self, app_version_id: uuid.UUID) -> DryRunOutcome:
        await self._check_cancelled()
        async with open_deploy_resources() as resources:
            async with self._res.session_factory() as session:
                application = await self._application(session)
            request = DeployRequest(
                application_id=application.id, app_version_id=app_version_id, dry_run=True
            )
            secret = resources.settings.runtime_internal_secret.get_secret_value()
            try:
                async with resources.client_factory() as client:
                    response = await client.post(
                        DEPLOYMENTS_PATH,
                        json=request.model_dump(mode="json"),
                        headers={"Authorization": f"Bearer {secret}"},
                    )
            except httpx.HTTPError as exc:
                raise AgentError(
                    "APP_RUNTIME_UNAVAILABLE",
                    f"無法連線到應用執行服務（{type(exc).__name__}），測試環境沒有部署",
                ) from None
        if response.status_code != 200:
            raise _runtime_error(response)
        try:
            result = DeployResult.model_validate(response.json()["data"])
        except (ValueError, KeyError, TypeError, ValidationError):
            raise AgentError("APP_RUNTIME_UNAVAILABLE", "應用執行服務回應的格式不正確") from None
        return DryRunOutcome(
            status=result.status,
            destructive=tuple(d.model_dump(mode="json") for d in result.destructive),
        )

    async def reject_version(self, app_version_id: uuid.UUID) -> None:
        async with self._res.session_factory() as session:
            version = await session.get(AppVersion, app_version_id, with_for_update=True)
            if version is not None:
                version.status = "rejected"
            await session.commit()

    # ---- 部署 ----

    async def deploy(self, app_version_id: uuid.UUID) -> DeployOutcome:
        await self._check_cancelled()
        async with self._res.session_factory() as session:
            parent = await session.get(AgentTask, self._task.parent_task_id)
            assert parent is not None  # noqa: S101
            application = await self._application(session)
            version = await session.get(AppVersion, app_version_id)
            assert version is not None  # noqa: S101 - 剛剛才建立
            try:
                # 與 api 的 create_deployment 共用：檢查進行中、取代「等待憑證」的舊部署、
                # 決定 rollback_from、建 queued 的部署
                deployment, superseded = await prepare_test_deployment(
                    session,
                    application.id,
                    version,
                    deployed_by=parent.created_by,
                    message="由生成流程排入部署",
                    triggered_by="agent",
                )
            except AppError as exc:
                await session.rollback()
                if exc.code == ErrorCode.DEPLOYMENT_IN_PROGRESS:
                    raise AgentError(
                        "APP_DEPLOYMENT_IN_PROGRESS",
                        "這個應用有部署正在進行，請等它完成後按「重新執行」",
                    ) from None
                raise
            deployment_id = deployment.id
            await session.commit()
        await publish_events(self._res.redis, superseded)
        await self.log("tool", tool="deploy", deployment_id=str(deployment_id))
        # 同一個 worker 程序直接執行；不排 Celery 再輪詢（單一並行名額時會自己等自己）
        try:
            status = await run_deployment(deployment_id)
        except asyncio.CancelledError:
            # 階段逾時（asyncio.wait_for）或任務被取消：部署不能停在 running，不然之後都會 409
            await asyncio.shield(self._abort_deployment(deployment_id))
            raise
        async with self._res.session_factory() as session:
            row = await session.get(Deployment, deployment_id, populate_existing=True)
            message: str | None = None
            if status == "waiting_secrets":
                message = (
                    "程式碼服務缺少應用憑證，部署停在「等待憑證」；請 IT Admin 在應用頁補齊憑證，"
                    "部署會自動接續"
                )
            elif row is not None and row.status != "succeeded":
                errors = [e for e in row.log if e.get("level") == "error"]
                message = str(errors[-1].get("message")) if errors else "部署沒有完成"
        return DeployOutcome(
            deployment_id=deployment_id,
            status="succeeded" if status == "succeeded" else "failed",
            error_message=message,
        )

    async def _abort_deployment(self, deployment_id: uuid.UUID) -> None:
        """還在 queued／running 的部署標成 failed 並寫日誌（測試版本不切換）。"""
        async with self._res.session_factory() as session:
            row = await session.scalar(
                select(Deployment)
                .where(Deployment.id == deployment_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if row is None or row.status not in _IN_PROGRESS:
                return
            row.status = "failed"
            row.completed_at = datetime.now(UTC)
            row.log = [
                *row.log,
                _entry(
                    "error",
                    "aborted",
                    "生成流程的發布階段逾時或被取消，部署已中止；請按「重新執行」",
                    error_code="DEPLOY_ABORTED",
                ),
            ]
            await session.commit()
        logger.warning("app_release_deployment_aborted", deployment_id=str(deployment_id))


def _runtime_error(response: httpx.Response) -> AgentError:
    code = f"HTTP_{response.status_code}"
    details: list[Any] = []
    try:
        error = response.json()["error"]
        code = str(error["code"])
        details = list(error.get("details") or [])
    except (ValueError, KeyError, TypeError):
        pass
    if code == "DSL_INVALID":
        paths = "；".join(
            f"{d.get('path')}：{d.get('message')}" for d in details[:5] if isinstance(d, dict)
        )
        return AgentError("AI_DSL_INVALID", f"應用定義沒有通過驗證：{paths}")
    return AgentError(
        "APP_RUNTIME_UNAVAILABLE", f"應用執行服務回傳錯誤（HTTP {response.status_code}，{code}）"
    )


__all__ = ["DbAppReleaseRuntime"]
