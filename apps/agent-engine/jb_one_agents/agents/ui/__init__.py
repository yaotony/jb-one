"""UI Agent（A04，#86）：階段 key `ui`，產出 Application DSL 的 pages、dashboards。"""

from jb_one_agents.agents.ui.graph import UI_AGENT_CODE, UI_SPEC, run_ui_agent
from jb_one_agents.agents.ui.prompt import STEP_LABELS, SYSTEM_PROMPT
from jb_one_agents.agents.ui.schema import (
    SUBMIT_PAGES_TOOL,
    SUBMIT_PAGES_TOOL_NAME,
    PagesFragment,
)

__all__ = [
    "STEP_LABELS",
    "SUBMIT_PAGES_TOOL",
    "SUBMIT_PAGES_TOOL_NAME",
    "SYSTEM_PROMPT",
    "UI_AGENT_CODE",
    "UI_SPEC",
    "PagesFragment",
    "run_ui_agent",
]
