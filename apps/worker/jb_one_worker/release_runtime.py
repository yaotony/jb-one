"""測試環境部署階段的 `ReleaseRuntime`（P4-f #54）：在 `DbCodeRuntime` 之上加合併、正式 image、
版本與部署。

- **合併**：只有這裡用平台的 Gitea 管理 token（`admin_git_factory`），`force=True` 略過 Gitea 的
  分支保護（狀態檢查與「分支落後 base」）；閘門由 `verify_services` 在平台這一端確認過。每合併一個
  PR 推 `pr.merged`、寫稽核 `application.pr_merged`。
- **正式 image**：`code_service_builds`（`trigger=merge`、branch main、本階段子任務的 task_id）→
  sandbox 佇列 → 輪詢到 passed／failed（受建置總時限限制，與程式碼階段共用）。
- **版本**：`app.services.app_versions.create_app_version`
  （`services`、`git_commit_hash` 明確帶入；`scan_status` 依合併建置的 trivy_image 結果，
  P5-c #74），
  DSL 沿用目前測試版本
  （沒有測試版本時用最大版本號的那一版；與只改 DSL 的版本沿用 `services` 的基準相同）。
- **部署**：建立 test 部署（`deployed_by`＝任務建立者），在這個程序內直接執行
  `deploy_flow.execute_deployment`（不排進 `agents` 佇列：一般 worker 一次只跑一個任務，
  排進去再等會卡住自己）。
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Any

from jb_one_codegen.manifest import MANIFEST_FILENAME, validate_manifest
from jb_one_git import GitClient, GitConflictError, GitError
from sqlalchemy import func, select

from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import AgentTask, AppVersion, AuditLog, CodeServiceBuild, Deployment
from app.models.code_service import TERMINAL_BUILD_STATUSES
from app.schemas.common import ErrorCode
from app.services.app_secrets import missing_secrets
from app.services.app_versions import create_app_version
from app.services.audit import sanitize_details
from app.services.code_services import create_build, upsert_service
from app.services.deployments import prepare_test_deployment
from app.services.security_gate import release_scan_status
from app.services.task_events import publish_events
from jb_one_agents.agents import AgentError
from jb_one_agents.agents.architect.contract.schema import ContractService
from jb_one_agents.agents.code import DeploymentResult, ReleaseImage, ReleaseVersion
from jb_one_worker.code_runtime import DbCodeRuntime
from jb_one_worker.deploy_flow import DeployOutcome, execute_deployment
from jb_one_worker.deploy_runtime import open_deploy_resources

logger = get_logger(__name__)

RELEASE_KEY = "release"
PUSH_CHECK = "push"
# 合併建置因資安掃描沒過（或弱點資料庫過期）失敗時，部署階段沿用同一個錯誤代碼（P5-c #74）
SECURITY_BUILD_ERRORS = frozenset({ErrorCode.SECURITY_GATE_BLOCKED, ErrorCode.SECURITY_DB_STALE})


def _result(outcome: DeployOutcome) -> DeploymentResult:
    return DeploymentResult(
        status=outcome.status,
        deployment_id=str(outcome.deployment_id),
        version=outcome.version,
        message=outcome.message,
        error_code=outcome.error_code,
        missing_secrets=tuple(outcome.missing_secrets),
        rollback_version=outcome.rollback_version,
        rollback_status=outcome.rollback_status,
    )


class DbReleaseRuntime(DbCodeRuntime):
    _admin: GitClient | None = None

    # ---- 進度 ----

    async def release_state(self) -> dict[str, Any]:
        async with self._res.session_factory() as session:
            data = await session.scalar(
                select(AgentTask.input).where(AgentTask.id == self._task.parent_task_id)
            )
        state = (data or {}).get(RELEASE_KEY)
        return dict(state) if isinstance(state, dict) else {}

    async def save_release_state(self, state: dict[str, Any]) -> None:
        async with self._res.session_factory() as session:
            parent = await session.get(AgentTask, self._task.parent_task_id, with_for_update=True)
            if parent is None:
                return
            parent.input = {**(parent.input or {}), RELEASE_KEY: json.loads(json.dumps(state))}
            await session.commit()

    async def _repo(self) -> tuple[uuid.UUID, str, str]:
        async with self._res.session_factory() as session:
            application = await self._application(session)
            if application.gitea_repo is None:
                raise AgentError("CODE_REPO_NOT_READY", "應用 repo 還沒建立完成")
            return application.id, application.gitea_repo, application.code

    # ---- 合併 ----

    def _admin_client(self) -> GitClient:
        if self._admin is None:
            factory = self._res.admin_git_factory
            if factory is None:
                raise AgentError("DEPLOY_NOT_CONFIGURED", "worker 尚未設定 Gitea 管理 client")
            try:
                self._admin = factory()
            except Exception as exc:  # 設定錯誤（GITEA_URL／GITEA_ADMIN_TOKEN）
                raise AgentError("DEPLOY_NOT_CONFIGURED", str(exc)) from None
        return self._admin

    async def aclose(self) -> None:
        try:
            if self._admin is not None:
                await self._admin.aclose()
        finally:
            self._admin = None
            await super().aclose()

    async def merge_pull_request(self, service: str, pr_number: int, head_commit: str) -> str:
        """合併閘門通過後合併 PR，只合併 `head_commit`（閘門確認過的那個 commit）。

        冪等：PR 已經合併、而且當時的 head 就是 `head_commit`（例如上次合併成功但進度沒存到、
        或有人先在 Gitea 按了合併）時直接採用；PR 被關閉、或合併的是別的 commit 時任務失敗。
        """
        application_id, repo, _ = await self._repo()
        admin = self._admin_client()
        merged_now = False
        try:
            current = await admin.get_pr(repo, pr_number)
            if current.merged:
                if current.head_sha != head_commit:
                    raise AgentError(
                        "DEPLOY_MERGE_FAILED",
                        f"{service} 的 PR #{pr_number} 已經合併，但合併的不是通過建置的 commit"
                        f"（{current.head_sha[:12]}）；請檢查 main 後重新執行",
                    )
                pull = current
            elif current.state == "closed":
                raise AgentError(
                    "DEPLOY_MERGE_FAILED",
                    f"{service} 的 PR #{pr_number} 已被關閉、沒有合併；請重新開 PR 後重新執行",
                )
            else:
                pull = await admin.merge_pr(
                    repo,
                    pr_number,
                    method="merge",
                    message=f"合併 {service}（PR #{pr_number}；任務 {self._task.parent_task_id}）",
                    force=True,
                    head_commit_id=head_commit,
                )
                merged_now = True
            sha = pull.merge_commit_sha or await admin.resolve_ref(repo, "main")
        except GitConflictError:
            raise AgentError(
                "DEPLOY_MERGE_FAILED",
                f"{service} 的分支在合併前有新的 commit（還沒建置與檢查），"
                f"PR #{pr_number} 沒有合併；"
                "請重新執行讓 AI 重新建置",
            ) from None
        except GitError as exc:
            raise AgentError(
                "DEPLOY_MERGE_FAILED", f"{service} 的 PR #{pr_number} 合併失敗：{exc.message}"
            ) from None
        await self.log(
            "tool",
            tool="repo.merge_pr",
            status="ok" if merged_now else "already_merged",
            service=service,
            pr=pr_number,
        )
        if merged_now:
            # 事件與稽核失敗不影響合併結果（進度由呼叫端立刻存進 input.release）
            try:
                await self._record_merge(application_id, service, pr_number, sha, pull.html_url)
            except Exception:
                logger.warning("pr_merged_record_failed", service=service, exc_info=True)
        return sha

    async def _record_merge(
        self,
        application_id: uuid.UUID,
        service: str,
        pr_number: int,
        sha: str,
        pr_url: str,
    ) -> None:
        async with self._res.session_factory() as session:
            event = await self._emit(
                session,
                "pr.merged",
                {
                    "task_id": self._task.id,
                    "parent_task_id": self._task.parent_task_id,
                    "stage": self._task.stage,
                    "service": service,
                    "pr_number": pr_number,
                    "pr_url": pr_url or None,
                    "merge_commit": sha,
                },
            )
            session.add(
                AuditLog(
                    user_id=None,
                    action="application.pr_merged",
                    resource_type="application",
                    resource_id=str(application_id),
                    details=sanitize_details(
                        {
                            "service": service,
                            "pr_number": pr_number,
                            "merge_commit": sha,
                            "task_id": str(self._task.parent_task_id),
                            "gate": "checks_passed",
                        }
                    ),
                )
            )
            await session.commit()
        await publish_events(self._res.redis, [event])

    async def main_head(self) -> str:
        _, repo, _ = await self._repo()
        git = await self.git_client()
        try:
            return await git.resolve_ref(repo, "main")
        except GitError as exc:
            raise AgentError("DEPLOY_MERGE_FAILED", f"讀取 main 失敗：{exc.message}") from None

    async def read_manifest(self, commit: str) -> dict[str, dict[str, Any]]:
        _, repo, _ = await self._repo()
        git = await self.git_client()
        try:
            data = json.loads(await git.read_file(repo, MANIFEST_FILENAME, commit))
        except (GitError, ValueError):
            raise AgentError(
                "DEPLOY_MANIFEST_INVALID", f"main（{commit[:12]}）讀不到合法的 {MANIFEST_FILENAME}"
            ) from None
        issues = validate_manifest(data)
        if issues:
            raise AgentError(
                "DEPLOY_MANIFEST_INVALID",
                f"main 的 {MANIFEST_FILENAME} 不合格：" + "；".join(str(i) for i in issues[:5]),
            )
        return {str(entry["name"]): dict(entry) for entry in data["services"]}

    # ---- 正式 image ----

    async def build_release(
        self, service: ContractService, *, commit: str, pr_number: int | None
    ) -> ReleaseImage:
        await self._check_cancelled()
        limit = self._res.settings.code_build_total_timeout_seconds
        remaining = limit - self._build_seconds
        if remaining <= 0:
            raise AgentError("CODE_BUILD_TIMEOUT", f"這次生成的建置總時間已達上限 {limit} 秒")
        async with self._res.session_factory() as session:
            application = await self._application(session)
            row, _ = await upsert_service(
                session, application.id, service.name, service.kind, service.purpose
            )
            previous = await session.scalar(
                select(func.max(CodeServiceBuild.attempt)).where(
                    CodeServiceBuild.service_id == row.id,
                    CodeServiceBuild.task_id == self._task.id,
                )
            )
            build = await create_build(
                session,
                row,
                trigger="merge",
                branch="main",
                commit=commit,
                pr_number=pr_number,
                task_id=self._task.id,
                attempt=int(previous or 0) + 1,
            )
            build_id, service_id = build.id, row.id
            await session.commit()
        try:
            self._res.enqueue_build(build_id)
        except Exception:
            await self._queue_unavailable(build_id, service_id)
        started = time.monotonic()
        try:
            while True:
                async with self._res.session_factory() as session:
                    current = await session.get(CodeServiceBuild, build_id)
                    if current is not None and current.status in TERMINAL_BUILD_STATUSES:
                        return self._release_image(service.name, current)
                await self._check_cancelled()
                if time.monotonic() - started > remaining:
                    raise AgentError(
                        "CODE_BUILD_TIMEOUT",
                        f"等待 {service.name} 的正式 image 超過建置總時限（{limit} 秒）",
                    )
                await asyncio.sleep(self._res.settings.code_build_poll_seconds)
        finally:
            self._build_seconds += time.monotonic() - started

    @staticmethod
    def _release_image(service: str, build: CodeServiceBuild) -> ReleaseImage:
        if build.status != "passed":
            if build.error_code in SECURITY_BUILD_ERRORS:
                raise AgentError(
                    str(build.error_code),
                    f"{service} 的正式 image 沒有通過資安掃描，沒有推送：{build.error_message}",
                )
            raise AgentError(
                "DEPLOY_RELEASE_BUILD_FAILED",
                f"{service} 的正式 image 建置失敗：{build.error_message or build.error_code}",
            )
        push = next((c for c in build.checks if c.get("name") == PUSH_CHECK), None)
        details = (push or {}).get("details") or []
        if not details or not build.image_digest:
            raise AgentError("DEPLOY_RELEASE_BUILD_FAILED", f"{service} 的正式 image 沒有推送紀錄")
        return ReleaseImage(
            service=service,
            image=str(details[0]),
            image_digest=build.image_digest,
            build_id=str(build.id),
        )

    # ---- 版本 ----

    async def _service_migration_flags(self, commit: str) -> dict[str, bool] | None:
        """main commit 上每個服務是否有自己的 migration（`<服務>/migrations/versions/*.py`）。

        正式部署（P5-e1 #139）在服務 migration 機制完成前擋下有 migration 的服務；讀不到 repo 樹時
        回 None（版本的服務不帶 `migrations`，正式部署會當成「無法確認」而擋下）。
        """
        _, repo, _ = await self._repo()
        git = await self.git_client()
        try:
            tree = await git.get_tree(repo, commit)
        except GitError:
            logger.warning("release_service_tree_unavailable", commit=commit[:12])
            return None
        flags: dict[str, bool] = {}
        for entry in tree:
            service, _, rest = entry.path.partition("/")
            if (
                entry.type == "blob"
                and rest.startswith("migrations/versions/")
                and (rest.endswith(".py"))
            ):
                flags[service] = True
        return flags

    async def create_release_version(
        self, *, services: dict[str, dict[str, Any]], commit: str, summary: str
    ) -> ReleaseVersion:
        flags = await self._service_migration_flags(commit)
        if flags is not None:
            services = {
                name: {**entry, "migrations": bool(flags.get(name, False))}
                for name, entry in services.items()
            }
        async with self._res.session_factory() as session:
            application = await self._application(session)
            base: AppVersion | None = None
            if application.test_version_id is not None:
                base = await session.get(AppVersion, application.test_version_id)
            if base is None:
                base = await session.scalar(
                    select(AppVersion)
                    .where(AppVersion.application_id == application.id)
                    .order_by(AppVersion.version.desc())
                    .limit(1)
                )
            if base is None:
                raise AgentError(
                    "DEPLOY_NO_DSL",
                    "這個應用還沒有任何 Application DSL 版本，無法產生可部署的版本；"
                    "請先產生並確認 DSL 後重新執行",
                )
            scan_status = await release_scan_status(
                session,
                [
                    str(entry.get("build_id"))
                    for entry in services.values()
                    if entry.get("build_id")
                ],
            )
            if services and scan_status == "not_applicable":
                scan_status = "not_run"  # 有服務但沒有建置紀錄（不應發生）
            version = await create_app_version(
                session,
                application.id,
                dict(base.dsl),
                created_by=self._task.created_by,
                change_summary=summary,
                source_task_id=self._task.parent_task_id,
                services=services,
                git_commit_hash=commit,
                scan_status=scan_status,
            )
            await session.commit()
            return ReleaseVersion(id=str(version.id), version=version.version)

    # ---- 部署 ----

    async def _new_deployment(self, app_version_id: uuid.UUID) -> uuid.UUID:
        async with self._res.session_factory() as session:
            app_row = await self._application(session)
            version = await session.get(AppVersion, app_version_id)
            assert version is not None  # noqa: S101 - 剛建立
            try:
                deployment, superseded = await prepare_test_deployment(
                    session,
                    app_row.id,
                    version,
                    deployed_by=self._task.created_by,
                    message="AI 任務合併 PR 後部署到測試環境",
                    triggered_by="agent",
                )
            except AppError as exc:
                await session.rollback()
                if exc.code == ErrorCode.DEPLOYMENT_IN_PROGRESS:
                    raise AgentError(
                        "DEPLOYMENT_IN_PROGRESS",
                        "這個應用有其他部署正在進行，請等它完成後重新執行",
                    ) from None
                raise
            await session.commit()
            deployment_id = deployment.id
        await publish_events(self._res.redis, superseded)
        return deployment_id

    async def _execute(self, deployment_id: uuid.UUID) -> DeploymentResult:
        async with open_deploy_resources() as resources:
            outcome = await execute_deployment(resources, deployment_id, task_id=self._task.id)
        return _result(outcome)

    async def deploy_release(self, app_version_id: str) -> DeploymentResult:
        deployment_id = await self._new_deployment(uuid.UUID(app_version_id))
        return await self._execute(deployment_id)

    async def resume_deployment(self, deployment_id: str, app_version_id: str) -> DeploymentResult:
        async with self._res.session_factory() as session:
            deployment = await session.get(Deployment, uuid.UUID(deployment_id))
            version = await session.get(AppVersion, uuid.UUID(app_version_id))
            status = deployment.status if deployment is not None else None
            number = version.version if version is not None else None
            missing: list[str] = []
            if status == "waiting_secrets" and deployment is not None:
                missing = await missing_secrets(
                    session, deployment.application_id, version.services if version else {}
                )
        if status == "queued":
            return await self._execute(uuid.UUID(deployment_id))
        if status == "succeeded":
            return DeploymentResult("succeeded", deployment_id, number)
        if status == "waiting_secrets":
            return DeploymentResult(
                "waiting_secrets",
                deployment_id,
                number,
                "等待應用憑證",
                "SECRETS_MISSING",
                tuple(missing),
            )
        if status == "running":
            raise AgentError("DEPLOYMENT_IN_PROGRESS", "這筆部署正在進行，請等它完成後重新執行")
        # 失敗或找不到：對同一個版本重新部署（重新執行任務時）
        return await self.deploy_release(app_version_id)
