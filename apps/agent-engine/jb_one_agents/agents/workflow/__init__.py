"""Workflow Agent（A08，#86）：階段 key `workflow`，產出 Application DSL 的 approvals。"""

from jb_one_agents.agents.workflow.graph import (
    WORKFLOW_AGENT_CODE,
    WORKFLOW_SPEC,
    run_workflow_agent,
)
from jb_one_agents.agents.workflow.prompt import STEP_LABELS, SYSTEM_PROMPT
from jb_one_agents.agents.workflow.schema import (
    SUBMIT_APPROVALS_TOOL,
    SUBMIT_APPROVALS_TOOL_NAME,
    ApprovalsFragment,
)

__all__ = [
    "STEP_LABELS",
    "SUBMIT_APPROVALS_TOOL",
    "SUBMIT_APPROVALS_TOOL_NAME",
    "SYSTEM_PROMPT",
    "WORKFLOW_AGENT_CODE",
    "WORKFLOW_SPEC",
    "ApprovalsFragment",
    "run_workflow_agent",
]
