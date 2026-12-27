"""已實作 Agent 的註冊表。

- `AGENT_DEFINITIONS`：階段 → Agent（Orchestrator 任務樹裡的階段，worker 依此決定要跑哪個 Agent）。
  同一個 Agent 可以註冊多個階段（例如 A03 的服務合約子圖在 `architecture`，DSL 子圖在
  `app_skeleton`；A05 的 DSL 子圖在 `data_model`，程式碼階段在 `database`），每個階段各自的工具
  清單與步驟。
- 程式碼階段（#53）：`database`（A05）、`backend`（A06）、`frontend`（A07）、`build`（建置與檢查，
  平台邏輯、不呼叫模型）。它們需要 `CodeRuntime`（`code_stage=True`），由 worker 在合約確認後依序
  執行。
- 測試環境部署（P4-f #54）：`deployment`（A11，平台邏輯、不呼叫模型）合併 PR、建正式 image、產生
  版本並部署；需要 `ReleaseRuntime`（worker 依階段 key 選 `DbReleaseRuntime`）。worker 設定
  `CODE_AUTO_MERGE_ENABLED=false` 時不執行它，停在「建置通過、待合併」。
- Metadata 階段（#86）：`app_skeleton`（A03）、`data_model`（A05）、`ui`（A04）、`workflow`（A08）
  是四個 DSL Agent（共用 `agents/generation/` 的生成子圖，工具只有提交工具與 `read_dsl_schema`）；
  `app_release`（A11）是平台邏輯（組裝、驗證、建版本、dry-run、部署測試環境，`release_stage=True`
  需要 `AppReleaseRuntime`（worker 的 `DbAppReleaseRuntime`）、`uses_model=False`、沒有任何工具）。
- 自動化流程（P6-g2 #72）：`automation`（A08 的第二個子圖）依部署後的 DSL、已確認需求與知識庫檢索
  產生 n8n 流程草稿；需要 `AutomationRuntime`（`automation_stage=True`，worker 的
  `DbAutomationRuntime`）。內部工具只有 `knowledge_search`（由節點呼叫）；交給模型的只有
  `submit_automation_flows`。
- 測試（P5-b1 #75）：`testing`（A09，平台邏輯、不呼叫模型）依 DSL 產生 api／permission／workflow
  案例並引用建置結果的 unit 案例，經 runtime 的 QA 內部介面執行；需要 `QaStageRuntime`
  （`qa_stage=True`，worker 的 `DbQaStageRuntime`）、`uses_model=False`、沒有任何工具。
- `MAINTENANCE_AGENT`：A12 Maintenance Agent（不在任務樹裡；異常紀錄觸發的診斷任務，#57）。
- 每個 Agent 的工具清單在 `jb_one_agents.tools.AGENT_TOOLS`（資安邊界，ADR-0005）。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from jb_one_agents.agents.architect import (
    ARCHITECT_AGENT_CODE,
    CONTRACT_STEP_LABELS,
    run_contract_agent,
)
from jb_one_agents.agents.architect.contract.schema import SUBMIT_CONTRACT_TOOL_NAME
from jb_one_agents.agents.architect.dsl import (
    STEP_LABELS as APP_SKELETON_STEP_LABELS,
)
from jb_one_agents.agents.architect.dsl import (
    SUBMIT_APP_SKELETON_TOOL_NAME,
    run_app_skeleton_agent,
)
from jb_one_agents.agents.backend import BACKEND_AGENT_CODE, run_backend_agent
from jb_one_agents.agents.base import AgentResult
from jb_one_agents.agents.code.build_stage import STEP_LABELS as BUILD_STEP_LABELS
from jb_one_agents.agents.code.build_stage import run_build_stage
from jb_one_agents.agents.code.deploy_stage import STEP_LABELS as DEPLOY_STEP_LABELS
from jb_one_agents.agents.code.deploy_stage import run_deployment_stage
from jb_one_agents.agents.code.graph import STEP_LABELS as SERVICE_STEP_LABELS
from jb_one_agents.agents.code.loop import SUBMIT_WORK_TOOL_NAME
from jb_one_agents.agents.database import DATABASE_AGENT_CODE, run_database_agent
from jb_one_agents.agents.database import STEP_LABELS as DATABASE_STEP_LABELS
from jb_one_agents.agents.database.dsl import (
    STEP_LABELS as DATA_MODEL_STEP_LABELS,
)
from jb_one_agents.agents.database.dsl import (
    SUBMIT_DATA_MODEL_TOOL_NAME,
    run_data_model_agent,
)
from jb_one_agents.agents.frontend import FRONTEND_AGENT_CODE, run_frontend_agent
from jb_one_agents.agents.generation.release import RELEASE_STEP_LABELS, run_app_release
from jb_one_agents.agents.generation.schema_tool import READ_DSL_SCHEMA_TOOL_NAME
from jb_one_agents.agents.maintenance import (
    MAINTENANCE_AGENT_CODE,
    MaintenanceResult,
    MaintenanceRuntime,
    run_maintenance_agent,
)
from jb_one_agents.agents.maintenance.prompt import STEP_LABELS as MAINTENANCE_STEPS
from jb_one_agents.agents.qa.stage import QA_AGENT_CODE, QA_STEP_LABELS, run_testing_stage
from jb_one_agents.agents.requirement import REQUIREMENT_AGENT_CODE, run_requirement_agent
from jb_one_agents.agents.requirement.prompt import STEP_LABELS
from jb_one_agents.agents.requirement.schema import ASK_TOOL_NAME, SUBMIT_TOOL_NAME
from jb_one_agents.agents.ui import STEP_LABELS as UI_STEP_LABELS
from jb_one_agents.agents.ui import UI_AGENT_CODE, run_ui_agent
from jb_one_agents.agents.ui.schema import SUBMIT_PAGES_TOOL_NAME
from jb_one_agents.agents.workflow import STEP_LABELS as WORKFLOW_STEP_LABELS
from jb_one_agents.agents.workflow import WORKFLOW_AGENT_CODE, run_workflow_agent
from jb_one_agents.agents.workflow.automation import (
    AUTOMATION_STAGE,
    SUBMIT_AUTOMATION_TOOL_NAME,
    run_automation_agent,
)
from jb_one_agents.agents.workflow.automation import STEP_LABELS as AUTOMATION_STEP_LABELS
from jb_one_agents.agents.workflow.schema import SUBMIT_APPROVALS_TOOL_NAME
from jb_one_agents.orchestrator.stages import QA_STAGE_KEY
from jb_one_agents.tools import (
    AGENT_TOOLS,
    ARCHITECT_CONTRACT_TOOLS,
    AUTOMATION_TOOLS,
    BACKEND_TOOLS,
    BUILD_STAGE_TOOLS,
    DATABASE_TOOLS,
    DEPLOY_STAGE_TOOLS,
    FRONTEND_TOOLS,
    GENERATION_TOOLS,
    MAINTENANCE_TOOLS,
    QA_STAGE_TOOLS,
    RELEASE_TOOLS,
    REQUIREMENT_TOOLS,
)

BUILD_STAGE_CODE = "A11"
DEPLOY_STAGE = "deployment"
RELEASE_STAGE_CODE = "A11"


@dataclass(frozen=True)
class AgentDefinition:
    code: str
    stage: str
    # 內部工具（`tools/__init__.py` 的 TOOLS）
    tools: tuple[str, ...]
    steps: tuple[tuple[str, str], ...]
    # 參數是 AgentRuntime；code_stage=True 時是 CodeRuntime（jb_one_agents.agents.code.ports）
    run: Callable[[Any], Awaitable[AgentResult]]
    # 交給模型的結構化輸出工具（模型只能用它們提交結果，沒有其他動作）
    model_tools: tuple[str, ...] = ()
    # 程式碼階段（#53）：需要 CodeRuntime（應用 repo、建置）；有工作時才要求對應 Agent 已啟用
    code_stage: bool = False
    # 會呼叫模型（False：平台邏輯，例如建置與檢查階段；不檢查 Agent 是否啟用）
    uses_model: bool = True
    # 產生版本與測試部署階段（#86）：需要 AppReleaseRuntime（建版本、dry-run、部署）
    release_stage: bool = False
    # 測試階段（P5-b1 #75）：需要 QaStageRuntime（建立並執行一次 QA）
    qa_stage: bool = False
    # 自動化流程階段（P6-g2 #72）：需要 AutomationRuntime（讀部署後的 DSL、寫流程草稿）
    automation_stage: bool = False


AGENT_DEFINITIONS: dict[str, AgentDefinition] = {
    "requirement": AgentDefinition(
        code=REQUIREMENT_AGENT_CODE,
        stage="requirement",
        tools=REQUIREMENT_TOOLS,
        steps=STEP_LABELS,
        run=run_requirement_agent,
        model_tools=(SUBMIT_TOOL_NAME, ASK_TOOL_NAME),
    ),
    "app_skeleton": AgentDefinition(
        code=ARCHITECT_AGENT_CODE,
        stage="app_skeleton",
        tools=GENERATION_TOOLS,
        steps=APP_SKELETON_STEP_LABELS,
        run=run_app_skeleton_agent,
        model_tools=(SUBMIT_APP_SKELETON_TOOL_NAME, READ_DSL_SCHEMA_TOOL_NAME),
    ),
    "data_model": AgentDefinition(
        code=DATABASE_AGENT_CODE,
        stage="data_model",
        tools=GENERATION_TOOLS,
        steps=DATA_MODEL_STEP_LABELS,
        run=run_data_model_agent,
        model_tools=(SUBMIT_DATA_MODEL_TOOL_NAME, READ_DSL_SCHEMA_TOOL_NAME),
    ),
    "ui": AgentDefinition(
        code=UI_AGENT_CODE,
        stage="ui",
        tools=GENERATION_TOOLS,
        steps=UI_STEP_LABELS,
        run=run_ui_agent,
        model_tools=(SUBMIT_PAGES_TOOL_NAME, READ_DSL_SCHEMA_TOOL_NAME),
    ),
    "workflow": AgentDefinition(
        code=WORKFLOW_AGENT_CODE,
        stage="workflow",
        tools=GENERATION_TOOLS,
        steps=WORKFLOW_STEP_LABELS,
        run=run_workflow_agent,
        model_tools=(SUBMIT_APPROVALS_TOOL_NAME, READ_DSL_SCHEMA_TOOL_NAME),
    ),
    "app_release": AgentDefinition(
        code=RELEASE_STAGE_CODE,
        stage="app_release",
        tools=RELEASE_TOOLS,
        steps=RELEASE_STEP_LABELS,
        run=run_app_release,
        uses_model=False,
        release_stage=True,
    ),
    AUTOMATION_STAGE: AgentDefinition(
        code=WORKFLOW_AGENT_CODE,
        stage=AUTOMATION_STAGE,
        tools=AUTOMATION_TOOLS,
        steps=AUTOMATION_STEP_LABELS,
        run=run_automation_agent,
        model_tools=(SUBMIT_AUTOMATION_TOOL_NAME,),
        automation_stage=True,
    ),
    "architecture": AgentDefinition(
        code=ARCHITECT_AGENT_CODE,
        stage="architecture",
        tools=ARCHITECT_CONTRACT_TOOLS,
        steps=CONTRACT_STEP_LABELS,
        run=run_contract_agent,
        model_tools=(SUBMIT_CONTRACT_TOOL_NAME,),
    ),
    "database": AgentDefinition(
        code=DATABASE_AGENT_CODE,
        stage="database",
        tools=DATABASE_TOOLS,
        steps=DATABASE_STEP_LABELS,
        run=run_database_agent,
        model_tools=(SUBMIT_WORK_TOOL_NAME,),
        code_stage=True,
    ),
    "backend": AgentDefinition(
        code=BACKEND_AGENT_CODE,
        stage="backend",
        tools=BACKEND_TOOLS,
        steps=SERVICE_STEP_LABELS,
        run=run_backend_agent,
        model_tools=(SUBMIT_WORK_TOOL_NAME,),
        code_stage=True,
    ),
    "frontend": AgentDefinition(
        code=FRONTEND_AGENT_CODE,
        stage="frontend",
        tools=FRONTEND_TOOLS,
        steps=SERVICE_STEP_LABELS,
        run=run_frontend_agent,
        model_tools=(SUBMIT_WORK_TOOL_NAME,),
        code_stage=True,
    ),
    "build": AgentDefinition(
        code=BUILD_STAGE_CODE,
        stage="build",
        tools=BUILD_STAGE_TOOLS,
        steps=BUILD_STEP_LABELS,
        run=run_build_stage,
        code_stage=True,
        uses_model=False,
    ),
    DEPLOY_STAGE: AgentDefinition(
        code=BUILD_STAGE_CODE,
        stage=DEPLOY_STAGE,
        tools=DEPLOY_STAGE_TOOLS,
        steps=DEPLOY_STEP_LABELS,
        run=run_deployment_stage,
        code_stage=True,
        uses_model=False,
    ),
    QA_STAGE_KEY: AgentDefinition(
        code=QA_AGENT_CODE,
        stage=QA_STAGE_KEY,
        tools=QA_STAGE_TOOLS,
        steps=QA_STEP_LABELS,
        run=run_testing_stage,
        uses_model=False,
        qa_stage=True,
    ),
}


def agent_for_stage(stage: str) -> AgentDefinition | None:
    return AGENT_DEFINITIONS.get(stage)


@dataclass(frozen=True)
class MaintenanceAgentDefinition:
    code: str
    task_type: str
    tools: tuple[str, ...]
    steps: tuple[tuple[str, str], ...]
    run: Callable[[MaintenanceRuntime], Awaitable[MaintenanceResult]]


DIAGNOSE_TASK_TYPE = "diagnose"

MAINTENANCE_AGENT = MaintenanceAgentDefinition(
    code=MAINTENANCE_AGENT_CODE,
    task_type=DIAGNOSE_TASK_TYPE,
    tools=MAINTENANCE_TOOLS,
    steps=MAINTENANCE_STEPS,
    run=run_maintenance_agent,
)


def agent_tools(agent_code: str) -> tuple[str, ...]:
    """Agent 的工具清單（沒有實作的 Agent 回空）。"""
    return AGENT_TOOLS.get(agent_code, ())
