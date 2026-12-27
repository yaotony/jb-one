"""白名單動作 `restart_code_service`：重啟不健康的程式碼服務 container（P7-h #60）。

- 目標：`<環境>/<應用代碼>/<服務名稱>`，例如 `production/crm/report_api`（`code_service_unhealthy`
  異常的 target 就是這個格式）。環境是 `production` 或 `test`。
- 前置檢查：應用存在、這個環境有目前版本；目前版本最近一次成功的部署有這個服務（取它的
  container 名稱、port、health_path）；這個應用這個環境沒有進行中的部署（部署會自己處理
  container）；
  有設定派工（`dispatch_service_restart`）。
- 執行：commit 之後派一份 `ServiceRestartJob` 到 sandbox 佇列（`jb_one.run_service_restart`），
  由 sandbox-worker 的 `ServiceDeployer.restart` 重啟**標籤相符的既有 container**（不建立、
  不換版本、  不碰其他 container），再照部署的規則做健康檢查。**這個模組不呼叫 Docker API**。
- 驗證：輪詢 sandbox-worker 寫在 Redis 的結果（最多 `action_wait_seconds`），重啟成功而且健康檢查
  通過才算通過。
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select

from app.models import Application, Deployment, Incident
from app.services.alert_rule_catalog import CODE_SERVICE_UNHEALTHY
from app.services.remediation.base import (
    ActionContext,
    CheckResult,
    ExecutionResult,
    VerificationResult,
)
from app.services.remediation.base import RemediationAction as Action

CODE = "restart_code_service"
ENVIRONMENTS = ("production", "test")
_IN_PROGRESS = ("queued", "running")


def parse_target(target: str) -> tuple[str, str, str] | None:
    """`production/crm/report_api` → (環境, 應用代碼, 服務)；格式不對回 None。"""
    parts = target.strip().split("/")
    if len(parts) != 3 or not all(parts) or parts[0] not in ENVIRONMENTS:
        return None
    return parts[0], parts[1], parts[2]


def result_key(prefix: str, job_id: str) -> str:
    """sandbox-worker 寫結果的位置（與 `jb_one_worker.service_deploys.result_key` 相同格式）。"""
    return f"{prefix}:result:{job_id}"


class RestartCodeService(Action):
    code = CODE
    name = "重啟不健康的程式碼服務"
    description = (
        "經 sandbox-worker 重啟應用目前版本的程式碼服務 container（不換版本），重啟後做健康檢查"
    )
    target_type = "code_service"
    target_hint = "<環境>/<應用代碼>/<服務名稱>，例如 production/crm/report_api"
    default_hourly_limit = 2

    def suggest_target(self, incident: Incident) -> str | None:
        if incident.rule_code == CODE_SERVICE_UNHEALTHY and parse_target(incident.target):
            return incident.target
        return None

    async def precheck(self, ctx: ActionContext) -> CheckResult:
        parsed = parse_target(ctx.target)
        if parsed is None:
            return CheckResult(False, f"目標格式不正確，應為 {self.target_hint}")
        environment, app_code, service = parsed
        details: dict[str, Any] = {
            "environment": environment,
            "app_code": app_code,
            "service": service,
        }
        if ctx.deps.dispatch_service_restart is None:
            return CheckResult(False, "沒有設定重啟服務的派工（sandbox 佇列），無法執行", details)
        application = await ctx.session.scalar(
            select(Application).where(Application.code == app_code)
        )
        if application is None:
            return CheckResult(False, "找不到這個應用", details)
        version_id = (
            application.current_version_id
            if environment == "production"
            else application.test_version_id
        )
        if version_id is None:
            return CheckResult(False, "這個應用還沒有部署到這個環境", details)
        busy = await ctx.session.scalar(
            select(Deployment.id)
            .where(
                Deployment.application_id == application.id,
                Deployment.environment == environment,
                Deployment.status.in_(_IN_PROGRESS),
            )
            .limit(1)
        )
        if busy is not None:
            return CheckResult(False, "這個應用有部署正在進行，部署會自己處理 container", details)
        deployment = await ctx.session.scalar(
            select(Deployment)
            .where(
                Deployment.application_id == application.id,
                Deployment.environment == environment,
                Deployment.app_version_id == version_id,
                Deployment.status == "succeeded",
            )
            .order_by(Deployment.created_at.desc(), Deployment.id.desc())
            .limit(1)
        )
        services = (deployment.plan or {}).get("services") if deployment is not None else None
        entry = services.get(service) if isinstance(services, dict) else None
        if not isinstance(entry, dict):
            return CheckResult(False, "目前版本沒有這個程式碼服務", details)
        url = urlsplit(str(entry.get("base_url") or ""))
        if not url.hostname or not url.port:
            return CheckResult(False, "部署紀錄沒有這個服務的位址，無法判斷要重啟哪個 container")
        ctx.state.update(
            {
                "environment": environment,
                "app_code": app_code,
                "service": service,
                "container_name": url.hostname,
                "port": url.port,
                "health_path": str(entry.get("health_path") or "/healthz"),
                "deployment_id": str(deployment.id) if deployment is not None else None,
            }
        )
        details.update(container=url.hostname, deployment_id=ctx.state["deployment_id"])
        return CheckResult(True, "找到目前版本的服務 container，可以重啟", details)

    async def execute(self, ctx: ActionContext) -> ExecutionResult:
        dispatch = ctx.deps.dispatch_service_restart
        assert dispatch is not None  # noqa: S101 - precheck 已確認
        job_id = uuid.uuid4().hex
        wait = ctx.deps.action_wait_seconds
        job = {
            "job_id": job_id,
            "app_code": ctx.state["app_code"],
            "environment": ctx.state["environment"],
            "service": ctx.state["service"],
            "container_name": ctx.state["container_name"],
            "port": ctx.state["port"],
            "health_path": ctx.state["health_path"],
            "deadline": time.time() + wait,
            "health_retries": 3,
            # 重啟（最多 10 秒）＋3 次健康檢查要在驗證的等待時間內做完
            "health_timeout_seconds": max(1.0, min(30.0, wait / 5)),
        }
        ctx.state["job_id"] = job_id

        async def after_commit() -> None:
            dispatch(job)

        return ExecutionResult(
            "已把重啟工作交給 sandbox-worker",
            {
                "job_id": job_id,
                "service": ctx.state["service"],
                "container": ctx.state["container_name"],
            },
            after_commit=(after_commit,),
        )

    async def verify(self, ctx: ActionContext) -> VerificationResult:
        job_id = ctx.state.get("job_id")
        if not job_id:
            return VerificationResult(False, "沒有派出重啟工作")
        key = result_key(ctx.deps.service_deploy_key_prefix, str(job_id))
        deadline = time.monotonic() + ctx.deps.action_wait_seconds
        while True:
            raw = await ctx.deps.redis.get(key)
            if raw is not None:
                break
            if time.monotonic() >= deadline:
                return VerificationResult(
                    False,
                    f"{ctx.deps.action_wait_seconds:g} 秒內沒有收到重啟結果"
                    "（sandbox-worker 可能忙碌）",
                    {"job_id": job_id},
                )
            await asyncio.sleep(ctx.deps.action_poll_seconds)
        result = json.loads(raw)
        details = {
            "job_id": job_id,
            "status": result.get("status"),
            "error_code": result.get("error_code"),
            "services": result.get("services") or {},
        }
        if result.get("status") == "succeeded":
            return VerificationResult(True, str(result.get("message") or "已重啟且健康"), details)
        return VerificationResult(False, str(result.get("message") or "重啟失敗"), details)
