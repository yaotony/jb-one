"""Database Agent（A05，#53）：合約宣告資料表的 api 服務 → Alembic migration 與合成資料。"""

from jb_one_agents.agents.database.graph import DATABASE_GRAPH, run_database_agent
from jb_one_agents.agents.database.prompt import STEP_LABELS, SYSTEM_PROMPT

DATABASE_AGENT_CODE = "A05"

__all__ = [
    "DATABASE_AGENT_CODE",
    "DATABASE_GRAPH",
    "STEP_LABELS",
    "SYSTEM_PROMPT",
    "run_database_agent",
]
