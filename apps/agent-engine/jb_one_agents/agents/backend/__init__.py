"""Backend Agent（A06，#53）：合約裡的 api 服務 → FastAPI 實作、測試、PR、建置與自動修正。"""

from __future__ import annotations

from jb_one_agents.agents.backend.prompt import SYSTEM_PROMPT
from jb_one_agents.agents.base import AgentResult
from jb_one_agents.agents.code.graph import STEP_LABELS, run_service_agent
from jb_one_agents.agents.code.pipeline import AgentProfile
from jb_one_agents.agents.code.ports import CodeRuntime
from jb_one_agents.tools import BACKEND_TOOLS

BACKEND_AGENT_CODE = "A06"
RESULT_KEY = "code_backend"

PROFILE = AgentProfile(
    code=BACKEND_AGENT_CODE,
    name="Backend Agent",
    kind="api",
    system_prompt=SYSTEM_PROMPT,
    tools=BACKEND_TOOLS,
)


async def run_backend_agent(runtime: CodeRuntime) -> AgentResult:
    return await run_service_agent(runtime, PROFILE, RESULT_KEY)


__all__ = ["BACKEND_AGENT_CODE", "PROFILE", "STEP_LABELS", "SYSTEM_PROMPT", "run_backend_agent"]
