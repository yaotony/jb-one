"""Frontend Agent（A07，#53）：合約裡的 page 服務 → Next.js 頁面、測試、PR、建置與自動修正。"""

from __future__ import annotations

from jb_one_agents.agents.base import AgentResult
from jb_one_agents.agents.code.graph import STEP_LABELS, run_service_agent
from jb_one_agents.agents.code.pipeline import AgentProfile
from jb_one_agents.agents.code.ports import CodeRuntime
from jb_one_agents.agents.frontend.prompt import SYSTEM_PROMPT
from jb_one_agents.tools import FRONTEND_TOOLS

FRONTEND_AGENT_CODE = "A07"
RESULT_KEY = "code_frontend"

PROFILE = AgentProfile(
    code=FRONTEND_AGENT_CODE,
    name="Frontend Agent",
    kind="page",
    system_prompt=SYSTEM_PROMPT,
    tools=FRONTEND_TOOLS,
)


async def run_frontend_agent(runtime: CodeRuntime) -> AgentResult:
    return await run_service_agent(runtime, PROFILE, RESULT_KEY)


__all__ = ["FRONTEND_AGENT_CODE", "PROFILE", "STEP_LABELS", "SYSTEM_PROMPT", "run_frontend_agent"]
