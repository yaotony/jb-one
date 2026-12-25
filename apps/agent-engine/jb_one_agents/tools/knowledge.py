"""內部工具 `knowledge_search`：檢索企業知識庫（P6-g1，#64；ADR-0015）。

Agent 這一側只定義介面（名稱、參數 schema、回傳型別）；實際查詢由 runtime 提供
（`AgentRuntime.search_knowledge`：worker 以發起者的身分與任務的專案呼叫 `search_knowledge()`）。
Agent 不直連資料表，也無法指定要以誰的身分檢索（`AGENT_RULES.md`）。

每次呼叫都寫一筆 `agent_executions.log`：文件 ID、段落 ID、標題、分數，不寫段落全文。
"""

from __future__ import annotations

from jb_one_agents.agents.base import AgentRuntime, KnowledgePassage
from jb_one_llm import ToolDefinition

KNOWLEDGE_SEARCH_TOOL_NAME = "knowledge_search"
KNOWLEDGE_SEARCH_MAX_LIMIT = 8
KNOWLEDGE_SEARCH_DEFAULT_LIMIT = 5
KNOWLEDGE_QUERY_MAX_CHARS = 1000

KNOWLEDGE_SEARCH_TOOL = ToolDefinition(
    name=KNOWLEDGE_SEARCH_TOOL_NAME,
    description=(
        "檢索企業知識庫（公司規定、流程、範本等文件），回傳最相關的段落與來源。"
        "只會查到任務發起者有權限看的文件。"
    ),
    input_schema={
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "要查的問題或關鍵描述"},
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": KNOWLEDGE_SEARCH_MAX_LIMIT,
                "description": f"最多回傳幾個段落（上限 {KNOWLEDGE_SEARCH_MAX_LIMIT}）",
            },
        },
        "required": ["query"],
    },
)


def hit_log_entry(passage: KnowledgePassage) -> dict[str, object]:
    return {
        "document_id": str(passage.document_id),
        "chunk_id": str(passage.chunk_id),
        "title": passage.document_title,
        "ordinal": passage.ordinal,
        "score": passage.score,
    }


async def knowledge_search(
    runtime: AgentRuntime, query: str, *, limit: int = KNOWLEDGE_SEARCH_DEFAULT_LIMIT
) -> list[KnowledgePassage]:
    """查詢知識庫並記執行日誌。查詢句空白時不呼叫 runtime，回空清單。

    檢索失敗的 `GatewayError` 不在這裡吞掉：由呼叫的節點決定（Requirement Agent 只記警告並繼續）。
    """
    cleaned = query.strip()[:KNOWLEDGE_QUERY_MAX_CHARS]
    if not cleaned:
        return []
    limit = max(1, min(limit, KNOWLEDGE_SEARCH_MAX_LIMIT))
    passages = await runtime.search_knowledge(cleaned, limit=limit)
    await runtime.log(
        "tool",
        tool=KNOWLEDGE_SEARCH_TOOL_NAME,
        query_chars=len(cleaned),
        limit=limit,
        hit_count=len(passages),
        hits=[hit_log_entry(p) for p in passages],
    )
    return passages
