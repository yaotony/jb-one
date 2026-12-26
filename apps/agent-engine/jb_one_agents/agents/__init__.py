"""各 Agent 的定義（ADR-0005：prompt、工具、流程都在程式碼裡）。"""

from jb_one_agents.agents.base import (
    DOCUMENT_FILENAMES,
    MARKDOWN_DOCUMENTS,
    AgentError,
    AgentResult,
    AgentRuntime,
    AttachmentInput,
    ContextDocument,
    ContextLimits,
    ConversationMessage,
    DocumentRef,
    DocumentType,
    ProjectContext,
)
from jb_one_agents.agents.registry import (
    AGENT_DEFINITIONS,
    DIAGNOSE_TASK_TYPE,
    MAINTENANCE_AGENT,
    AgentDefinition,
    MaintenanceAgentDefinition,
    agent_for_stage,
    agent_tools,
)

__all__ = [
    "AGENT_DEFINITIONS",
    "DIAGNOSE_TASK_TYPE",
    "DOCUMENT_FILENAMES",
    "MAINTENANCE_AGENT",
    "MARKDOWN_DOCUMENTS",
    "AgentDefinition",
    "AgentError",
    "AgentResult",
    "AgentRuntime",
    "AttachmentInput",
    "ContextDocument",
    "ContextLimits",
    "ConversationMessage",
    "DocumentRef",
    "DocumentType",
    "MaintenanceAgentDefinition",
    "ProjectContext",
    "agent_for_stage",
    "agent_tools",
]
