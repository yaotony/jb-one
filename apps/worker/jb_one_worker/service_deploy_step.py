"""部署步驟：啟動程式碼服務 container（P4-f #54，#82 的 `DeployStep`）。

在 runtime 套用 DSL schema 之後、切換 `test_version_id` 之前執行
（`DeploymentRunner(steps=[...])`）。一般 worker 沒有 Docker socket，
所以用 `DispatchAndPollStep` 範本：

1. **dispatch**：讀目標版本的 `app_versions.services`
   （image、port、health_path、required_secrets），每個服務組出環境變數：
   `JB_ONE_APP_CODE`、`JB_ONE_SERVICE_NAME`、`JB_ONE_SIGNING_KEY`
   （應用專屬的衍生金鑰，`derive_app_signing_key`）、`APP_DB_SCHEMA`
   （#82 的 `app_<code>_test`）、`PORT`、`DATABASE_URL`（有設定樣板時）、
   page 服務的 `API_SERVICE_URL`，以及**這個服務** manifest 宣告的應用憑證
   （解密自 `app_secrets`）。整包 JSON 用 `SecretCipher` 加密後才放進工作，派到 sandbox 佇列。
2. **poll**：讀 sandbox-worker 寫在 Redis 的結果。
3. 結果寫進 `deployments.plan["services"]`：
   `{服務: {kind, image_digest, base_url, port, health_path, status, detail}}`；
   平台代理（#49）只讀 succeeded 部署的 `base_url`。

失敗（`DeployStepError`）的錯誤碼：`SERVICE_START_FAILED`、`SERVICE_HEALTH_CHECK_FAILED`、
`STEP_TIMEOUT`（這三個會觸發自動退回上一版，見 `deploy_flow`）、`SECRETS_MISSING`（正常情況下
`deploy_flow` 事先就把部署改成「等待憑證」，這裡只是最後防線）、`SERVICE_DEPLOY_NOT_CONFIGURED`。

目標版本沒有服務、而且目前測試版本也沒有服務時什麼都不做（不派工、不寫 `plan.services`、
不寫日誌），所以只有 DSL 的應用部署流程與 #82 完全相同。
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

from jb_one_codegen.keys import derive_app_signing_key
from jb_one_sandbox import service_base_url, service_container_name, service_fingerprint
from sqlalchemy import select

from app.core.crypto import SecretCipher
from app.models import Application, AppVersion
from app.services.app_secrets import decrypt_secrets, missing_secrets
from jb_one_worker.deploy_runtime import DeployResources
from jb_one_worker.deploys import DeployContext, DeployStepError, DispatchAndPollStep, StepPoll
from jb_one_worker.service_deploys import (
    GENERATION_TTL_SECONDS,
    ServiceDeployItem,
    ServiceDeployJob,
    generation_key,
    result_key,
)

SECRETS_MISSING = "SECRETS_MISSING"
NOT_CONFIGURED = "SERVICE_DEPLOY_NOT_CONFIGURED"
INVALID_VERSION = "SERVICE_VERSION_INVALID"
STEP_NAME = "services"


def app_schema(code: str) -> str:
    """#82 的應用 schema／角色名稱（與 `jb_one_runtime.db.app_role_name` 相同規則）。"""
    return f"app_{code}_test"


def _services_of(version: AppVersion) -> dict[str, dict[str, Any]]:
    return {
        name: dict(entry)
        for name, entry in sorted((version.services or {}).items())
        if isinstance(entry, dict)
    }


class ServicesDeployStep(DispatchAndPollStep):
    name = STEP_NAME
    plan_key = "services"

    def __init__(self, resources: DeployResources) -> None:
        self._res = resources
        settings = resources.settings
        self.poll_interval_seconds = settings.code_service_deploy_poll_seconds
        self.timeout_seconds = settings.code_service_deploy_timeout_seconds

    async def _load(
        self, ctx: DeployContext
    ) -> tuple[Application, AppVersion, dict[str, dict[str, Any]], bool]:
        async with self._res.session_factory() as session:
            application = await session.get(Application, ctx.application_id)
            version = await session.get(AppVersion, ctx.app_version_id)
            assert application is not None and version is not None  # noqa: S101 - FK 保證
            current_has_services = False
            if application.test_version_id is not None:
                current = await session.scalar(
                    select(AppVersion.services).where(AppVersion.id == application.test_version_id)
                )
                current_has_services = bool(current)
            return application, version, _services_of(version), current_has_services

    async def __call__(self, ctx: DeployContext) -> None:
        _, _, services, current_has_services = await self._load(ctx)
        if not services and not current_has_services:
            return
        await super().__call__(ctx)

    # ---- dispatch ----

    def _cipher(self) -> SecretCipher:
        key = self._res.settings.secrets_encryption_key
        if key is None:
            raise DeployStepError(
                NOT_CONFIGURED, "部署任務尚未設定 SECRETS_ENCRYPTION_KEY，無法啟動程式碼服務"
            )
        return SecretCipher(key.get_secret_value())

    def _signing_key(self, code: str) -> str:
        secret = self._res.settings.service_signing_secret
        if secret is None:
            raise DeployStepError(
                NOT_CONFIGURED, "部署任務尚未設定 SERVICE_SIGNING_SECRET，無法啟動程式碼服務"
            )
        return derive_app_signing_key(secret.get_secret_value(), code)

    def _database_url(self, code: str) -> str | None:
        template = self._res.settings.code_service_database_url_template
        if template is None:
            return None
        schema = app_schema(code)
        # 用 replace 而不是 str.format：密碼裡有 { } 時 format 會丟 KeyError，
        # 例外訊息會帶出密碼片段
        value = template.get_secret_value()
        for key, replacement in (("{role}", schema), ("{schema}", schema), ("{code}", code)):
            value = value.replace(key, replacement)
        return value

    async def dispatch(self, ctx: DeployContext) -> str:
        application, version, services, _ = await self._load(ctx)
        code = application.code
        cipher = self._cipher()
        async with self._res.session_factory() as session:
            missing = await missing_secrets(session, application.id, services)
            if missing:
                raise DeployStepError(
                    SECRETS_MISSING, "缺少應用憑證：" + "、".join(missing), fields=missing
                )
            needed = {
                name
                for entry in services.values()
                for name in entry.get("required_secrets") or []
                if isinstance(name, str)
            }
            secrets = await decrypt_secrets(session, cipher, application.id, needed)
        signing_key = self._signing_key(code) if services else ""
        database_url = self._database_url(code)
        # api 服務先算：page 服務的 API_SERVICE_URL 要用它的位址
        ordered = sorted(services.items(), key=lambda kv: (kv[1].get("kind") != "api", kv[0]))
        urls: dict[str, str] = {}
        items: list[ServiceDeployItem] = []
        for name, entry in ordered:
            try:
                image = str(entry["image"])
                digest = str(entry["image_digest"])
                port = int(entry["port"])
                health_path = str(entry.get("health_path") or "/healthz")
                kind = str(entry.get("kind") or "api")
            except (KeyError, TypeError, ValueError):
                raise DeployStepError(
                    INVALID_VERSION, f"版本 v{version.version} 的服務 {name} 缺少 image 或 port"
                ) from None
            env: dict[str, str] = {
                "JB_ONE_APP_CODE": code,
                "JB_ONE_SERVICE_NAME": name,
                "JB_ONE_SIGNING_KEY": signing_key,
                "APP_DB_SCHEMA": app_schema(code),
                "PORT": str(port),
            }
            if database_url is not None:
                env["DATABASE_URL"] = database_url
            api_service = entry.get("api_service")
            if isinstance(api_service, str) and api_service in urls:
                env["API_SERVICE_URL"] = urls[api_service]
            for secret_name in entry.get("required_secrets") or []:
                if secret_name in secrets:
                    env[secret_name] = secrets[secret_name]
            container = service_container_name(code, name, service_fingerprint(digest, env))
            urls[name] = service_base_url(container, port)
            items.append(
                ServiceDeployItem(
                    name=name,
                    kind=kind,
                    container_name=container,
                    image=image,
                    image_digest=digest,
                    port=port,
                    health_path=health_path,
                    env_ciphertext=cipher.encrypt(json.dumps(env, sort_keys=True)),
                )
            )
        job = ServiceDeployJob(
            job_id=uuid.uuid4().hex,
            deployment_id=str(ctx.deployment_id),
            app_code=code,
            app_version_id=str(version.id),
            # sandbox 端過了這個時間就放棄（這一步已經逾時、不再等它）
            deadline=time.time() + self.timeout_seconds,
            services=items,
        )
        # 世代：這個應用比這次更舊的服務工作（例如逾時後還在排隊的）在 sandbox 端一律放棄
        await self._res.redis.set(
            generation_key(self._res.settings.service_deploy_redis_key_prefix, code),
            str(ctx.deployment_id),
            ex=GENERATION_TTL_SECONDS,
        )
        self._res.dispatch_service_deploy(job.model_dump(mode="json"))
        return job.job_id

    # ---- poll ----

    async def poll(self, ctx: DeployContext, job_id: str) -> StepPoll:
        key = result_key(self._res.settings.service_deploy_redis_key_prefix, job_id)
        raw = await self._res.redis.get(key)
        if raw is None:
            return StepPoll("running")
        result = json.loads(raw)
        services = result.get("services") or {}
        if result.get("status") == "succeeded":
            return StepPoll("succeeded", detail=services)
        return StepPoll(
            "failed",
            detail=services,
            error_code=str(result.get("error_code") or "SERVICE_START_FAILED"),
            message=str(result.get("message") or "程式碼服務啟動失敗"),
        )
