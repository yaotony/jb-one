"""A04 UI 子圖（#86）：用 `generation.core` 的共用生成迴圈。"""

from __future__ import annotations

from jb_one_agents.agents.base import AgentResult, AgentRuntime
from jb_one_agents.agents.generation.core import GenerationSpec, run_generation_stage
from jb_one_agents.agents.ui.prompt import STEP_LABELS, SYSTEM_PROMPT, build_user_prompt
from jb_one_agents.agents.ui.schema import SUBMIT_PAGES_TOOL, PagesFragment

UI_AGENT_CODE = "A04"

UI_SPEC = GenerationSpec(
    stage="ui",
    agent_code=UI_AGENT_CODE,
    name="UI 生成",
    system_prompt=SYSTEM_PROMPT,
    submit_tool=SUBMIT_PAGES_TOOL,
    fragment_model=PagesFragment,
    build_user_prompt=build_user_prompt,
    step_labels=STEP_LABELS,
    max_tokens=32_000,
)


async def run_ui_agent(runtime: AgentRuntime) -> AgentResult:
    return await run_generation_stage(runtime, UI_SPEC)
