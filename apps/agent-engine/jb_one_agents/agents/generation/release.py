"""`app_release` 階段（A11，平台邏輯、不呼叫模型，#86）：組裝 DSL、建版本、dry-run、部署測試環境。

    assemble（四段片段 → 整份 DSL → `jb_one_dsl.validate`）
    → version（建 `app_versions`，狀態 validated）
    → dry_run（runtime 預覽結構變更；有破壞性變更 → 版本標 rejected、階段失敗）
    → deploy（建 deployments 並在同一個 worker 程序內執行到結束；失敗 → 階段失敗）
    → 對話回「已部署 vN」與測試環境連結

階段失敗的錯誤代碼：`AI_DSL_INVALID`、`APP_DEPLOY_REJECTED`、`APP_DEPLOY_FAILED`
（worker 對應到 `dsl_invalid`、`deploy_rejected`、`deploy_failed` 三個失敗原因）。
資料庫與 runtime 呼叫都在 worker 的 `AppReleaseRuntime` 實作裡；這裡只有流程與訊息。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from jb_one_agents.agents.base import AgentError, AgentResult, AgentRuntime
from jb_one_agents.agents.generation.artifacts import build_artifact
from jb_one_agents.agents.generation.fragments import assemble_dsl
from jb_one_agents.orchestrator.stages import GENERATION_STAGE_KEYS, STAGES_BY_KEY
from jb_one_dsl import validate

RELEASE_STEP_LABELS: tuple[tuple[str, str], ...] = (
    ("assemble", "組裝並驗證應用定義"),
    ("version", "建立應用版本"),
    ("dry_run", "檢查資料結構變更"),
    ("deploy", "部署到測試環境"),
)
CHANGE_SUMMARY_LIMIT = 2000
_ISSUE_LIMIT = 5


@dataclass(frozen=True)
class AppReleaseInputs:
    application_id: uuid.UUID
    app_code: str
    # 這個應用還沒有任何 app_versions（第一次生成：版本建立時一併更新 applications.name）
    first_generation: bool
    # stage → dsl_fragment、stage → summary（四個 DSL 階段）
    fragments: dict[str, dict[str, Any]]
    summaries: dict[str, str]
    previous_dsl: dict[str, Any] | None
    # 這一版 REQUIREMENTS.json 的 specification id、需求文件版本
    source_specification_id: uuid.UUID | None
    documents_version: int | None


@dataclass(frozen=True)
class DryRunOutcome:
    """runtime dry-run 的結果：`planned`（可部署）、`noop`、`rejected`（有破壞性變更）。

    `destructive`：每筆至少有 `entity`、`field`（可為 None）、`message`、`suggestion`。
    """

    status: str
    destructive: tuple[Mapping[str, Any], ...] = ()


@dataclass(frozen=True)
class DeployOutcome:
    deployment_id: uuid.UUID
    # succeeded｜failed
    status: str
    error_message: str | None = None


class AppReleaseRuntime(AgentRuntime, Protocol):
    async def load_release_inputs(self) -> AppReleaseInputs: ...

    async def create_version(
        self, dsl: dict[str, Any], *, change_summary: str, app_name: str | None
    ) -> tuple[uuid.UUID, int]:
        """建立 `validated` 的 app_versions；`app_name` 不是 None 時一併更新應用名稱。
        回傳 (版本 id, 版本號)。DSL 驗證失敗丟 `AgentError("AI_DSL_INVALID")`。"""
        ...

    async def dry_run(self, app_version_id: uuid.UUID) -> DryRunOutcome: ...

    async def reject_version(self, app_version_id: uuid.UUID) -> None: ...

    async def deploy(self, app_version_id: uuid.UUID) -> DeployOutcome: ...


async def _step(rt: AgentRuntime, step: str, status: str, **data: Any) -> None:
    await rt.log("step", step=step, status=status, **data)


def _stage_lines(inputs: AppReleaseInputs) -> list[tuple[str, str]]:
    return [
        (STAGES_BY_KEY[stage].name, (inputs.summaries.get(stage) or "").strip() or "（沒有摘要）")
        for stage in GENERATION_STAGE_KEYS
    ]


def _rejected_message(outcome: DryRunOutcome) -> str:
    parts: list[str] = []
    for change in outcome.destructive[:_ISSUE_LIMIT]:
        field = change.get("field")
        where = f"{change.get('entity')}.{field}" if field else str(change.get("entity"))
        suggestion = change.get("suggestion")
        hint = f"（建議：{suggestion}）" if suggestion else ""
        parts.append(f"{where}：{change.get('message')}{hint}")
    more = "…" if len(outcome.destructive) > _ISSUE_LIMIT else ""
    return (
        f"測試環境只允許加法變更，這一版有 {len(outcome.destructive)} 個破壞性變更："
        + "；".join(parts)
        + more
    )


def release_message(name: str, version: int, code: str, lines: list[tuple[str, str]]) -> str:
    """對話裡的 Agent 訊息，含測試環境連結 `/apps/<code>/test`。

    P5-e1 #139 起 `/apps/<code>` 是正式環境。
    """
    body = "\n".join(f"- {label}：{text}" for label, text in lines)
    return (
        f"應用「{name}」v{version} 已部署到測試環境。\n這一版：\n{body}\n"
        f"開啟測試環境：/apps/{code}/test"
    )


async def run_app_release(runtime: AppReleaseRuntime) -> AgentResult:
    rt = runtime
    inputs = await rt.load_release_inputs()

    # 1. 組裝並驗證
    await _step(rt, "assemble", "started")
    missing = [s for s in GENERATION_STAGE_KEYS if s not in inputs.fragments]
    if missing:
        names = "、".join(STAGES_BY_KEY[s].name for s in missing)
        raise AgentError("AI_NO_PREVIOUS_STAGE", f"找不到「{names}」階段的產出，請重新執行這個任務")
    dsl = assemble_dsl(inputs.fragments, app_code=inputs.app_code, previous_dsl=inputs.previous_dsl)
    result = validate(dsl)
    if not result.ok:
        detail = "；".join(f"{i.path}：{i.message}" for i in result.issues[:_ISSUE_LIMIT])
        raise AgentError("AI_DSL_INVALID", f"組裝後的應用定義沒有通過驗證：{detail}")
    await _step(rt, "assemble", "completed", entities=len(dsl["entities"]), pages=len(dsl["pages"]))

    # 2. 建版本
    await _step(rt, "version", "started")
    lines = _stage_lines(inputs)
    change_summary = "\n".join(f"{label}：{text}" for label, text in lines)[:CHANGE_SUMMARY_LIMIT]
    app_name = str(dsl["app"]["name"])
    version_id, version = await rt.create_version(
        dsl,
        change_summary=change_summary,
        app_name=app_name if inputs.first_generation else None,
    )
    await _step(rt, "version", "completed", version=version)

    # 3. dry-run
    await _step(rt, "dry_run", "started")
    outcome = await rt.dry_run(version_id)
    if outcome.status == "rejected":
        await rt.reject_version(version_id)
        await _step(rt, "dry_run", "failed", destructive=len(outcome.destructive))
        raise AgentError("APP_DEPLOY_REJECTED", _rejected_message(outcome))
    await _step(rt, "dry_run", "completed", dry_run=outcome.status)

    # 4. 部署
    await _step(rt, "deploy", "started")
    deployed = await rt.deploy(version_id)
    if deployed.status != "succeeded":
        await _step(rt, "deploy", "failed", deployment_id=str(deployed.deployment_id))
        raise AgentError(
            "APP_DEPLOY_FAILED",
            f"部署到測試環境失敗：{deployed.error_message or '部署沒有完成'}",
        )
    await _step(rt, "deploy", "completed", deployment_id=str(deployed.deployment_id))

    url = f"/apps/{inputs.app_code}/test"
    await rt.post_message(release_message(app_name, version, inputs.app_code, lines))
    summary = f"已部署 v{version} 到測試環境"
    artifact = build_artifact(
        "app_release", {}, summary, version=version, stage_summaries=lines, link=url
    )
    return AgentResult(
        summary=summary,
        data={
            "summary": summary,
            "app_version_id": str(version_id),
            "app_version": version,
            "deployment_id": str(deployed.deployment_id),
            "app_code": inputs.app_code,
            "app_url": url,
            "artifact": artifact,
        },
    )
