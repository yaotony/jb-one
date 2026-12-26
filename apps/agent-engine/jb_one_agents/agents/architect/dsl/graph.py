"""A03 應用架構子圖（#86）：用 `generation.core` 的共用生成迴圈。"""

from __future__ import annotations

from jb_one_agents.agents.architect.dsl.prompt import STEP_LABELS, SYSTEM_PROMPT, build_user_prompt
from jb_one_agents.agents.architect.dsl.schema import (
    SUBMIT_APP_SKELETON_TOOL,
    AppSkeletonFragment,
)
from jb_one_agents.agents.base import AgentResult, AgentRuntime
from jb_one_agents.agents.generation.core import GenerationSpec, run_generation_stage

APP_SKELETON_SPEC = GenerationSpec(
    stage="app_skeleton",
    agent_code="A03",
    name="應用架構",
    system_prompt=SYSTEM_PROMPT,
    submit_tool=SUBMIT_APP_SKELETON_TOOL,
    fragment_model=AppSkeletonFragment,
    build_user_prompt=build_user_prompt,
    step_labels=STEP_LABELS,
    max_tokens=16_000,
)


async def run_app_skeleton_agent(runtime: AgentRuntime) -> AgentResult:
    return await run_generation_stage(runtime, APP_SKELETON_SPEC)
