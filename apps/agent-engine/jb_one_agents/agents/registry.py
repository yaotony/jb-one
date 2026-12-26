"""已實作 Agent 的註冊表。

- `AGENT_DEFINITIONS`：階段 → Agent（Orchestrator 任務樹裡的階段，worker 依此決定要跑哪個 Agent）。
- `MAINTENANCE_AGENT`：A12 Maintenance Agent（不在任務樹裡；異常紀錄觸發的診斷任務，#57）。
- 每個 Agent 的工具清單在 `jb_one_agents.tools.AGENT_TOOLS`（資安邊界，ADR-0005）。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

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
from jb_one_agents.tools import AGENT_TOOLS, MAINTENANCE_TOOLS, REQUIREMENT_TOOLS


@dataclass(frozen=True)
class AgentDefinition:
    code: str
    stage: str
    tools: tuple[str, ...]
    steps: tuple[tuple[str, str], ...]
    run: Callable[[AgentRuntime], Awaitable[AgentResult]]


AGENT_DEFINITIONS: dict[str, AgentDefinition] = {
    "requirement": AgentDefinition(
        code=REQUIREMENT_AGENT_CODE,
        stage="requirement",
        tools=REQUIREMENT_TOOLS,
        steps=STEP_LABELS,
        run=run_requirement_agent,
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
