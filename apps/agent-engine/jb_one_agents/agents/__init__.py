"""各 Agent 的定義（ADR-0005：prompt、工具、流程都在程式碼裡）。"""

from jb_one_agents.agents.base import (
    DOCUMENT_FILENAMES,
    MARKDOWN_DOCUMENTS,
    AgentError,
    AgentResult,
    AgentRuntime,
    AttachmentInput,
    ConversationMessage,
    DocumentRef,
    DocumentType,
)
from jb_one_agents.agents.registry import AGENT_DEFINITIONS, AgentDefinition, agent_for_stage

__all__ = [
    "AGENT_DEFINITIONS",
    "DOCUMENT_FILENAMES",
    "MARKDOWN_DOCUMENTS",
    "AgentDefinition",
    "AgentError",
    "AgentResult",
    "AgentRuntime",
    "AttachmentInput",
    "ConversationMessage",
    "DocumentRef",
    "DocumentType",
    "agent_for_stage",
]
