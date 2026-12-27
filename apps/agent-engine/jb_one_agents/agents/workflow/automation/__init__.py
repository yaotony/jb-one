"""A08 Workflow Agent 的自動化流程子圖（P6-g2 #72）：階段 key `automation`。

A08 有兩個子圖：`agents/workflow/`（階段 `workflow`，Metadata 階段產 DSL 的 approvals，#86）與
這裡（階段 `automation`，依部署後的 DSL 產 n8n 自動化流程草稿）。見 ADR-0022。
"""

from jb_one_agents.agents.workflow.automation.catalog import (
    AGENT_NODE_TYPES,
    COMPILED_NODE_TYPES,
    CONNECTION_PLACEHOLDER_RE,
    connection_placeholder,
)
from jb_one_agents.agents.workflow.automation.compile import compile_flow
from jb_one_agents.agents.workflow.automation.examples import sample_automation_fragment
from jb_one_agents.agents.workflow.automation.graph import (
    AUTOMATION_STAGE,
    run_automation_agent,
)
from jb_one_agents.agents.workflow.automation.ports import (
    AutomationInputs,
    AutomationRuntime,
    ExistingAgentFlow,
    FlowDraft,
    SavedFlow,
)
from jb_one_agents.agents.workflow.automation.prompt import STEP_LABELS, SYSTEM_PROMPT
from jb_one_agents.agents.workflow.automation.schema import (
    SUBMIT_AUTOMATION_TOOL,
    SUBMIT_AUTOMATION_TOOL_NAME,
    AutomationFragment,
)
from jb_one_agents.agents.workflow.automation.validate import flow_issues

__all__ = [
    "AGENT_NODE_TYPES",
    "AUTOMATION_STAGE",
    "COMPILED_NODE_TYPES",
    "CONNECTION_PLACEHOLDER_RE",
    "STEP_LABELS",
    "SUBMIT_AUTOMATION_TOOL",
    "SUBMIT_AUTOMATION_TOOL_NAME",
    "SYSTEM_PROMPT",
    "AutomationFragment",
    "AutomationInputs",
    "AutomationRuntime",
    "ExistingAgentFlow",
    "FlowDraft",
    "SavedFlow",
    "compile_flow",
    "connection_placeholder",
    "flow_issues",
    "run_automation_agent",
    "sample_automation_fragment",
]
