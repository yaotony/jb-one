"""已實作 Agent 的註冊表。

- `AGENT_DEFINITIONS`：階段 → Agent（Orchestrator 任務樹裡的階段，worker 依此決定要跑哪個 Agent）。
  同一個 Agent 可以註冊多個階段（例如 A03 的服務合約子圖在 `architecture`，Phase 3 的 DSL 子圖
  之後另外註冊一個階段 key），每個階段各自的工具清單與步驟。
- `MAINTENANCE_AGENT`：A12 Maintenance Agent（不在任務樹裡；異常紀錄觸發的診斷任務，#57）。
- 每個 Agent 的工具清單在 `jb_one_agents.tools.AGENT_TOOLS`（資安邊界，ADR-0005）。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from jb_one_agents.agents.architect import (
    ARCHITECT_AGENT_CODE,
    CONTRACT_STEP_LABELS,
    run_contract_agent,
)
from jb_one_agents.agents.architect.contract.schema import SUBMIT_CONTRACT_TOOL_NAME
from jb_one_agents.agents.base import AgentResult, AgentRuntime
from jb_one_agents.agents.maintenance import (
    MAINTENANCE_AGENT_CODE,
    MaintenanceResult,
    MaintenanceRuntime,
    run_maintenance_agent,
)
from jb_one_agents.agents.maintenance.prompt import STEP_LABELS as MAINTENANCE_STEPS
from jb_one_agents.agents.requirement import REQUIREMENT_AGENT_CODE, run_requirement_agent
from jb_one_agents.agents.requirement.prompt import STEP_LABELS
from jb_one_agents.agents.requirement.schema import ASK_TOOL_NAME, SUBMIT_TOOL_NAME
from jb_one_agents.tools import (
    AGENT_TOOLS,
    ARCHITECT_CONTRACT_TOOLS,
    MAINTENANCE_TOOLS,
    REQUIREMENT_TOOLS,
)


@dataclass(frozen=True)
class AgentDefinition:
    code: str
    stage: str
    # 內部工具（`tools/__init__.py` 的 TOOLS）
    tools: tuple[str, ...]
    steps: tuple[tuple[str, str], ...]
    run: Callable[[AgentRuntime], Awaitable[AgentResult]]
    # 交給模型的結構化輸出工具（模型只能用它們提交結果，沒有其他動作）
    model_tools: tuple[str, ...] = ()


AGENT_DEFINITIONS: dict[str, AgentDefinition] = {
    "requirement": AgentDefinition(
        code=REQUIREMENT_AGENT_CODE,
        stage="requirement",
        tools=REQUIREMENT_TOOLS,
        steps=STEP_LABELS,
        run=run_requirement_agent,
        model_tools=(SUBMIT_TOOL_NAME, ASK_TOOL_NAME),
    ),
    "architecture": AgentDefinition(
        code=ARCHITECT_AGENT_CODE,
        stage="architecture",
        tools=ARCHITECT_CONTRACT_TOOLS,
        steps=CONTRACT_STEP_LABELS,
        run=run_contract_agent,
        model_tools=(SUBMIT_CONTRACT_TOOL_NAME,),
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
