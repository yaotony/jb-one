"""測試環境部署階段（任務樹的 `deployment`，代碼 A11；P4-f #54）。平台邏輯、**不呼叫模型**。

建置與檢查階段通過（「建置通過、待合併」）之後由 worker 接著執行：

1. **合併閘門**（`verify_services`）：每個服務都有 PR、最近一次建置 passed、建置的 commit 就是
   feature branch 目前的 head。Phase 4 的閘門只有「所有檢查通過」；QA 與資安閘門在 Phase 5
   加進同一個位置（ADR-0006），不改資料表。
2. **合併**：依服務名稱順序，用平台的管理 token 把每個 PR 合併到 main（推 `pr.merged`）。
3. **正式 image**：讀 main 的 manifest（port、health_path、required_secrets），每個服務以
   main commit 在 sandbox-worker 建置並推到內部 registry（`code_service_builds.trigger=merge`）。
4. **版本**：產生新的 `app_versions`：`dsl`／`dsl_version` 沿用目前測試版本，`services` 鎖每個服務的
   image digest，`git_commit_hash`＝main commit，`source_task_id`＝這個任務。
5. **部署**：建立 test 部署並執行（#82 的部署流程＋啟動服務 container 與健康檢查）。

每一步的結果存在父任務 `input.release`，重新執行或補齊憑證後接續時不會重複合併或重建版本。

結果：
- 成功 → `code_status="deployed"`，父任務 succeeded。
- 缺應用憑證 → 部署「等待憑證」，本階段 `waiting_user`（`waiting_reason="secrets"`）；IT Admin 在
  `PUT /applications/{id}/secrets` 補齊後 api 讓本階段重新排入，直接接續部署。
- 健康檢查失敗 → 已自動退回上一版，丟 `AgentError("DEPLOY_ROLLED_BACK")`
  （任務 failed，原因是人話）。
- 其他部署失敗 → `AgentError("DEPLOY_FAILED")`。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from jb_one_agents.agents.architect.contract.schema import ContractService
from jb_one_agents.agents.base import AgentError, AgentResult
from jb_one_agents.agents.code.build_stage import verify_services
from jb_one_agents.agents.code.ports import CodeContext, CodeRuntime

DEPLOYED = "deployed"
SECRETS_WAITING_REASON = "secrets"
STEP_LABELS: tuple[tuple[str, str], ...] = (
    ("verify", "確認合併條件"),
    ("merge", "合併 PR 到 main"),
    ("release_build", "建置正式 image"),
    ("version", "產生應用版本"),
    ("deploy", "部署到測試環境"),
)


@dataclass(frozen=True)
class ReleaseImage:
    """推到內部 registry 的正式 image：`image` 是 `repository@sha256:...`。"""

    service: str
    image: str
    image_digest: str
    build_id: str


@dataclass(frozen=True)
class ReleaseVersion:
    id: str
    version: int


@dataclass(frozen=True)
class DeploymentResult:
    """部署（含自動退回）的結果。`status`：succeeded／failed／waiting_secrets／rolled_back。"""

    status: str
    deployment_id: str
    version: int | None = None
    message: str | None = None
    error_code: str | None = None
    missing_secrets: tuple[str, ...] = ()
    rollback_version: int | None = None
    rollback_status: str | None = None
    data: dict[str, Any] = field(default_factory=dict)


class ReleaseRuntime(CodeRuntime, Protocol):
    """部署階段的執行環境（CodeRuntime＋合併、正式 image、版本、部署）。

    worker 的實作是 `jb_one_worker.release_runtime.DbReleaseRuntime`。
    """

    async def release_state(self) -> dict[str, Any]:
        """父任務 `input.release`（這次部署已完成的步驟）。"""
        ...

    async def save_release_state(self, state: dict[str, Any]) -> None: ...

    async def merge_pull_request(self, service: str, pr_number: int, head_commit: str) -> str:
        """用管理 token 合併 PR（平台閘門已通過）、推 `pr.merged`；回傳 merge commit。

        只合併 `head_commit`（閘門確認過的 commit；head 變了丟 `AgentError`）。PR 已經合併而且
        當時的 head 就是 `head_commit` 時直接採用（冪等）。
        """
        ...

    async def main_head(self) -> str: ...

    async def read_manifest(self, commit: str) -> dict[str, dict[str, Any]]:
        """`commit` 的 `jb-one.manifest.json`：{服務名稱: manifest 項目}。"""
        ...

    async def build_release(
        self, service: ContractService, *, commit: str, pr_number: int | None
    ) -> ReleaseImage:
        """以 main commit 建置正式 image 並推到內部 registry；失敗丟 `AgentError`。"""
        ...

    async def create_release_version(
        self, *, services: dict[str, dict[str, Any]], commit: str, summary: str
    ) -> ReleaseVersion: ...

    async def deploy_release(self, app_version_id: str) -> DeploymentResult:
        """建立 test 部署並執行（含等待憑證、健康檢查、自動退回）。"""
        ...

    async def resume_deployment(self, deployment_id: str, app_version_id: str) -> DeploymentResult:
        """接續之前的部署：還在排隊就執行；已失敗就對同一個版本重新部署；成功就直接回傳。"""
        ...


def _services_entry(
    context: CodeContext, manifest: dict[str, dict[str, Any]], image: ReleaseImage
) -> dict[str, Any]:
    service = context.service(image.service)
    entry = manifest.get(image.service) or {}
    if not entry:
        raise AgentError(
            "DEPLOY_MANIFEST_INVALID", f"main 的 jb-one.manifest.json 沒有服務 {image.service}"
        )
    value: dict[str, Any] = {
        "kind": entry.get("kind") or service.kind,
        "image": image.image,
        "image_digest": image.image_digest,
        "port": entry.get("port"),
        "health_path": entry.get("health_path") or "/healthz",
        "required_secrets": list(entry.get("required_secrets") or []),
        "build_id": image.build_id,
    }
    if entry.get("api_service"):
        value["api_service"] = entry["api_service"]
    return value


def _finish(result: DeploymentResult, state: dict[str, Any]) -> AgentResult:
    version = result.version
    if result.status == "succeeded":
        merged = state.get("merged") or {}
        return AgentResult(
            summary=f"已合併 {len(merged)} 個 PR，v{version} 部署到測試環境並通過健康檢查",
            data={
                "code_status": DEPLOYED,
                "app_version_id": state.get("app_version_id"),
                "version": version,
                "deployment_id": result.deployment_id,
                "merge_commit": state.get("commit"),
                "images": {
                    k: v.get("image_digest") for k, v in (state.get("images") or {}).items()
                },
            },
        )
    if result.status == "waiting_secrets":
        missing = list(result.missing_secrets)
        return AgentResult(
            summary=f"v{version} 等待應用憑證：{'、'.join(missing)}",
            waiting_user=True,
            data={
                "waiting_reason": SECRETS_WAITING_REASON,
                "missing_secrets": missing,
                "deployment_id": result.deployment_id,
                "app_version_id": state.get("app_version_id"),
                "version": version,
                "questions": [],
            },
        )
    if result.status == "rolled_back":
        back = (
            f"已自動退回 v{result.rollback_version}"
            if result.rollback_status == "succeeded"
            else f"自動退回 v{result.rollback_version} 也沒有成功，請聯絡資訊中心"
        )
        raise AgentError(
            "DEPLOY_ROLLED_BACK",
            f"v{version} 部署到測試環境失敗：{result.message}；{back}。"
            "PR 已合併：環境問題（例如應用憑證、資料庫連線）排除後按「重新執行」"
            "會再部署同一個版本；"
            "程式碼需要修改時請提出新的需求",
        )
    raise AgentError("DEPLOY_FAILED", f"v{version} 部署到測試環境失敗：{result.message}")


async def run_deployment_stage(runtime: ReleaseRuntime) -> AgentResult:
    context = await runtime.load_code_context()
    state = await runtime.release_state()

    if state.get("deployment_id") and state.get("app_version_id"):
        await runtime.log("step", step="deploy", status="resumed")
        result = await runtime.resume_deployment(
            str(state["deployment_id"]), str(state["app_version_id"])
        )
        state["deployment_id"] = result.deployment_id
        await runtime.save_release_state(state)
        await runtime.log("step", step="deploy", status=result.status)
        return _finish(result, state)

    # 1. 合併閘門
    await runtime.log("step", step="verify", status="started")
    git = await runtime.git_client()
    pull_requests = await verify_services(runtime, context, git)
    await runtime.log("step", step="verify", status="completed", services=len(pull_requests))

    # 2. 合併（依服務名稱；已合併的跳過）
    merged: dict[str, str] = dict(state.get("merged") or {})
    for pull in sorted(pull_requests, key=lambda p: str(p["service"])):
        service = str(pull["service"])
        if service in merged:
            continue
        await runtime.log("step", step="merge", status="started", service=service)
        merged[service] = await runtime.merge_pull_request(
            service, int(pull["pr_number"]), str(pull["commit"])
        )
        state["merged"] = merged
        await runtime.save_release_state(state)
    commit = str(state.get("commit") or await runtime.main_head())
    state["commit"] = commit
    await runtime.save_release_state(state)
    await runtime.log(
        "step", step="merge", status="completed", commit=commit, merged=sorted(merged)
    )

    # 3. 正式 image
    manifest = await runtime.read_manifest(commit)
    numbers = {str(p["service"]): int(p["pr_number"]) for p in pull_requests}
    images: dict[str, dict[str, Any]] = dict(state.get("images") or {})
    for contract_service in context.contract.services:
        if contract_service.name in images:
            continue
        await runtime.log(
            "step", step="release_build", status="started", service=contract_service.name
        )
        image = await runtime.build_release(
            contract_service, commit=commit, pr_number=numbers.get(contract_service.name)
        )
        images[contract_service.name] = _services_entry(context, manifest, image)
        state["images"] = images
        await runtime.save_release_state(state)
    await runtime.log("step", step="release_build", status="completed", services=sorted(images))

    # 4. 版本
    if not state.get("app_version_id"):
        summary = (
            "合併 "
            + "、".join(f"{name}（PR #{numbers[name]}）" for name in sorted(numbers))
            + f"，main {commit[:12]}"
        )
        version = await runtime.create_release_version(
            services=images, commit=commit, summary=summary
        )
        state["app_version_id"] = version.id
        state["version"] = version.version
        await runtime.save_release_state(state)
        await runtime.log("step", step="version", status="completed", version=version.version)

    # 5. 部署
    await runtime.log("step", step="deploy", status="started")
    result = await runtime.deploy_release(str(state["app_version_id"]))
    state["deployment_id"] = result.deployment_id
    await runtime.save_release_state(state)
    await runtime.log("step", step="deploy", status=result.status)
    return _finish(result, state)
