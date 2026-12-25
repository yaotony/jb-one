"""已實作 Agent 的註冊表：階段 → Agent。worker 依此決定要跑哪個 Agent。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from jb_one_agents.agents.base import AgentResult, AgentRuntime
from jb_one_agents.agents.requirement import REQUIREMENT_AGENT_CODE, run_requirement_agent
from jb_one_agents.agents.requirement.prompt import STEP_LABELS
from jb_one_agents.tools import REQUIREMENT_TOOLS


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
