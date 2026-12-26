"""A03 的 DSL 子圖（#86）：階段 key `app_skeleton`，產出 Application DSL 的 app、roles、menu 與
skeleton 規劃（`result.dsl_fragment`）。

與 `contract/`（服務合約，階段 `architecture`）互不 import；共用 `agents/generation/` 的生成迴圈。
"""

from jb_one_agents.agents.architect.dsl.graph import APP_SKELETON_SPEC, run_app_skeleton_agent
from jb_one_agents.agents.architect.dsl.prompt import STEP_LABELS, SYSTEM_PROMPT
from jb_one_agents.agents.architect.dsl.schema import (
    SUBMIT_APP_SKELETON_TOOL,
    SUBMIT_APP_SKELETON_TOOL_NAME,
    AppSkeletonFragment,
)

__all__ = [
    "APP_SKELETON_SPEC",
    "STEP_LABELS",
    "SUBMIT_APP_SKELETON_TOOL",
    "SUBMIT_APP_SKELETON_TOOL_NAME",
    "SYSTEM_PROMPT",
    "AppSkeletonFragment",
    "run_app_skeleton_agent",
]
