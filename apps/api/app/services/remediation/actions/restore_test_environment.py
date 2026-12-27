"""白名單動作 `restore_test_environment`：回復測試環境失敗的部署（P7-h #60）。

測試環境最近一次部署失敗（例如程式碼服務起不來、又沒有自動退回成功）時，把測試環境部署回
**最後一次部署成功的版本**，讓測試環境回到一致的狀態（服務 container、schema 版本、指標）。

- 目標：應用代碼。
- 前置檢查：應用存在；測試環境最近一筆部署是 `failed`；沒有進行中的部署；有「最後一次部署
  成功、而且不是失敗那一版」的版本；有設定部署任務的派工（`enqueue_deployment`）。
- 執行：呼叫部署服務的 `prepare_test_deployment`（與
  `POST /applications/{id}/environments/test/rollback`
  同一個函式；`triggered_by=maintenance`，目標不是目前的測試版本時 `rollback=True`、記
  `rollback_from`；目標就是目前的測試版本時重新部署它）建立 queued 的部署，commit 之後交給部署任務
  （`jb_one.run_app_deployment`，worker 執行 `deploy_flow`）。
- 驗證：等部署結束（最多 `action_wait_seconds`）：`succeeded` 且測試版本是目標版本才算通過；
  失敗或還在進行都不算（轉待人工處置，請看部署紀錄）。
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

from sqlalchemy import select

from app.core.errors import AppError
from app.models import Application, AppVersion, Deployment
from app.services.deployments import prepare_test_deployment
from app.services.remediation.base import (
    ActionContext,
    CheckResult,
    ExecutionResult,
    VerificationResult,
)
from app.services.remediation.base import RemediationAction as Action
from app.services.task_events import publish_events

CODE = "restore_test_environment"
_IN_PROGRESS = ("queued", "running")


class RestoreTestEnvironment(Action):
    code = CODE
    name = "回復測試環境失敗部署"
    description = "測試環境最近一次部署失敗時，重新部署最後一次部署成功的版本"
    target_type = "test_environment"
    target_hint = "應用代碼"
    default_hourly_limit = 1

    async def _application(self, ctx: ActionContext) -> Application | None:
        code = ctx.target.strip()
        if not code:
            return None
        application: Application | None = await ctx.session.scalar(
            select(Application).where(Application.code == code)
        )
        return application

    async def precheck(self, ctx: ActionContext) -> CheckResult:
        if ctx.deps.enqueue_deployment is None:
            return CheckResult(False, "沒有設定部署任務的派工，無法執行")
        application = await self._application(ctx)
        if application is None:
            return CheckResult(False, "找不到這個應用")
        details: dict[str, Any] = {"application_id": str(application.id)}
        latest = await ctx.session.scalar(
            select(Deployment)
            .where(Deployment.application_id == application.id, Deployment.environment == "test")
            .order_by(Deployment.created_at.desc(), Deployment.id.desc())
            .limit(1)
        )
        if latest is None:
            return CheckResult(False, "這個應用沒有測試環境的部署紀錄", details)
        details["latest_deployment_id"] = str(latest.id)
        details["latest_status"] = latest.status
        if latest.status in _IN_PROGRESS:
            return CheckResult(False, "測試環境有部署正在進行", details)
        if latest.status != "failed":
            return CheckResult(False, f"測試環境最近一次部署是 {latest.status}，不是失敗", details)
        good = await ctx.session.scalar(
            select(Deployment)
            .where(
                Deployment.application_id == application.id,
                Deployment.environment == "test",
                Deployment.status == "succeeded",
                Deployment.app_version_id != latest.app_version_id,
            )
            .order_by(Deployment.created_at.desc(), Deployment.id.desc())
            .limit(1)
        )
        if good is None:
            return CheckResult(False, "沒有部署成功過的其他版本可以回復", details)
        version = await ctx.session.get(AppVersion, good.app_version_id)
        if version is None or version.status == "rejected":
            return CheckResult(False, "最後一次部署成功的版本已不能部署（已退回）", details)
        ctx.state.update(
            {
                "application_id": str(application.id),
                "target_version_id": str(version.id),
                "target_version": version.version,
                "failed_deployment_id": str(latest.id),
                "rollback": application.test_version_id not in (None, version.id),
            }
        )
        details.update(target_version=version.version, failed_deployment_id=str(latest.id))
        return CheckResult(
            True, f"測試環境最近一次部署失敗，可以回復到 v{version.version}", details
        )

    async def execute(self, ctx: ActionContext) -> ExecutionResult:
        enqueue = ctx.deps.enqueue_deployment
        assert enqueue is not None  # noqa: S101 - precheck 已確認
        version = await ctx.session.get(AppVersion, uuid.UUID(ctx.state["target_version_id"]))
        assert version is not None  # noqa: S101 - precheck 已確認
        try:
            deployment, superseded = await prepare_test_deployment(
                ctx.session,
                uuid.UUID(ctx.state["application_id"]),
                version,
                deployed_by=None,
                message=(
                    "Maintenance Agent 白名單動作：測試環境最近一次部署失敗，"
                    f"回復到 v{version.version}"
                ),
                rollback=bool(ctx.state["rollback"]),
                triggered_by="maintenance",
            )
        except AppError as exc:
            raise RuntimeError(exc.message) from None
        deployment_id = deployment.id
        ctx.state["deployment_id"] = str(deployment_id)
        redis = ctx.deps.redis

        async def after_commit() -> None:
            await publish_events(redis, superseded)
            enqueue(deployment_id)

        return ExecutionResult(
            f"已建立測試環境部署（v{version.version}）並交給部署任務",
            {
                "deployment_id": str(deployment_id),
                "target_version": version.version,
                "rollback": bool(ctx.state["rollback"]),
            },
            after_commit=(after_commit,),
        )

    async def verify(self, ctx: ActionContext) -> VerificationResult:
        raw_id = ctx.state.get("deployment_id")
        if not raw_id:
            return VerificationResult(False, "沒有建立回復部署")
        deployment_id = uuid.UUID(str(raw_id))
        deadline = time.monotonic() + ctx.deps.action_wait_seconds
        while True:
            deployment = await ctx.session.get(Deployment, deployment_id, populate_existing=True)
            status = None if deployment is None else deployment.status
            if status not in _IN_PROGRESS or time.monotonic() >= deadline:
                break
            await ctx.session.commit()  # 結束這次讀取的交易，下一輪看得到 worker 的寫入
            await asyncio.sleep(ctx.deps.action_poll_seconds)
        application = await ctx.session.get(
            Application, uuid.UUID(ctx.state["application_id"]), populate_existing=True
        )
        details = {"deployment_id": str(deployment_id), "status": status}
        target = ctx.state["target_version_id"]
        if (
            status == "succeeded"
            and application is not None
            and str(application.test_version_id) == target
        ):
            return VerificationResult(
                True, f"測試環境已回到 v{ctx.state['target_version']}", details
            )
        if status in _IN_PROGRESS:
            return VerificationResult(
                False, f"回復部署還在進行（{status}），請到部署紀錄確認結果", details
            )
        return VerificationResult(False, f"回復部署沒有成功（{status}）", details)
