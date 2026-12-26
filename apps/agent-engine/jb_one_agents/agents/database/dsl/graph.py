"""A05 資料模型子圖（#86）：用 `generation.core` 的共用生成迴圈。"""

from __future__ import annotations

from jb_one_agents.agents.base import AgentResult, AgentRuntime
from jb_one_agents.agents.database.dsl.prompt import STEP_LABELS, SYSTEM_PROMPT, build_user_prompt
from jb_one_agents.agents.database.dsl.schema import SUBMIT_DATA_MODEL_TOOL, DataModelFragment
from jb_one_agents.agents.generation.core import GenerationSpec, run_generation_stage

DATA_MODEL_SPEC = GenerationSpec(
    stage="data_model",
    agent_code="A05",
    name="資料模型",
    system_prompt=SYSTEM_PROMPT,
    submit_tool=SUBMIT_DATA_MODEL_TOOL,
    fragment_model=DataModelFragment,
    build_user_prompt=build_user_prompt,
    step_labels=STEP_LABELS,
    max_tokens=32_000,
)


async def run_data_model_agent(runtime: AgentRuntime) -> AgentResult:
    return await run_generation_stage(runtime, DATA_MODEL_SPEC)
