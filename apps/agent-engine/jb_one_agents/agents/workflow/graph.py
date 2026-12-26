"""A08 流程子圖（#86）：用 `generation.core` 的共用生成迴圈。"""

from __future__ import annotations

from jb_one_agents.agents.base import AgentResult, AgentRuntime
from jb_one_agents.agents.generation.core import GenerationSpec, run_generation_stage
from jb_one_agents.agents.workflow.prompt import STEP_LABELS, SYSTEM_PROMPT, build_user_prompt
from jb_one_agents.agents.workflow.schema import SUBMIT_APPROVALS_TOOL, ApprovalsFragment

WORKFLOW_AGENT_CODE = "A08"

WORKFLOW_SPEC = GenerationSpec(
    stage="workflow",
    agent_code=WORKFLOW_AGENT_CODE,
    name="流程",
    system_prompt=SYSTEM_PROMPT,
    submit_tool=SUBMIT_APPROVALS_TOOL,
    fragment_model=ApprovalsFragment,
    build_user_prompt=build_user_prompt,
    step_labels=STEP_LABELS,
    max_tokens=16_000,
)


async def run_workflow_agent(runtime: AgentRuntime) -> AgentResult:
    return await run_generation_stage(runtime, WORKFLOW_SPEC)
