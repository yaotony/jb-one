"""Requirement Agent 的知識庫檢索與引用（#64）：記憶體 runtime＋假 Provider，不需要資料庫。"""

from __future__ import annotations

import uuid
from typing import Any

from jb_one_agents.agents import (
    ConversationMessage,
    KnowledgePassage,
    KnowledgeSearchError,
    ProjectContext,
)
from jb_one_agents.agents.requirement import (
    ANSWER_TOOL_NAME,
    NO_KNOWLEDGE_ANSWER,
    SUBMIT_TOOL_NAME,
    run_requirement_agent,
)
from jb_one_agents.agents.requirement.knowledge import (
    CITATION_HEADING,
    CitedSource,
    build_query,
    resolve_sources,
    with_citations,
)
from jb_one_agents.orchestrator import skips_remaining_stages
from jb_one_agents.testing import InMemoryAgentRuntime, sample_requirements
from jb_one_agents.tools import (
    KNOWLEDGE_SEARCH_MAX_LIMIT,
    REQUIREMENT_TOOLS,
    TOOLS,
    knowledge_search,
)
from jb_one_llm import ProviderNotConfiguredError
from jb_one_llm.testing import FakeProvider, FakeStep, make_test_gateway


def _passage(title: str = "差旅規定", ordinal: int = 1, score: float = 0.8) -> KnowledgePassage:
    return KnowledgePassage(
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        document_title=title,
        ordinal=ordinal,
        content="出差住宿每晚上限 2500 元，出差前要填寫申請單。",
        score=score,
    )


def _runtime(fake: FakeProvider, **kwargs: Any) -> InMemoryAgentRuntime:
    messages = kwargs.pop("messages", [ConversationMessage("user", "幫我建一套出差申請系統")])
    return InMemoryAgentRuntime(make_test_gateway(providers=[fake]), messages=messages, **kwargs)


def _submit(**overrides: Any) -> FakeStep:
    return FakeStep.reply(
        "",
        tool_calls=[("toolu_s", SUBMIT_TOOL_NAME, sample_requirements(**overrides))],
        input_tokens=1000,
        output_tokens=2000,
    )


def _answer(**payload: Any) -> FakeStep:
    return FakeStep.reply(
        "", tool_calls=[("toolu_a", ANSWER_TOOL_NAME, payload)], input_tokens=500, output_tokens=100
    )


def _summary() -> FakeStep:
    return FakeStep.reply("摘要", input_tokens=100, output_tokens=50)


# ---- 工具 ----


def test_knowledge_search_is_in_the_requirement_tool_list() -> None:
    assert "knowledge_search" in REQUIREMENT_TOOLS and "knowledge_search" in TOOLS


async def test_tool_clamps_limit_skips_blank_query_and_logs_ids_not_content() -> None:
    passage = _passage()
    runtime = _runtime(FakeProvider([]), knowledge=[passage] * 20)
    assert await knowledge_search(runtime, "   ") == []
    assert runtime.knowledge_queries == [] and runtime.logs == []

    hits = await knowledge_search(runtime, " 出差住宿上限 ", limit=50)
    assert len(hits) == KNOWLEDGE_SEARCH_MAX_LIMIT
    assert runtime.knowledge_queries == ["出差住宿上限"]
    [entry] = runtime.logs
    assert entry["tool"] == "knowledge_search" and entry["hit_count"] == 8
    assert entry["hits"][0] == {
        "document_id": str(passage.document_id),
        "chunk_id": str(passage.chunk_id),
        "title": "差旅規定",
        "ordinal": 1,
        "score": 0.8,
    }
    assert "2500" not in str(entry)


# ---- 引用的組合規則 ----


def test_resolve_sources_drops_unknown_labels_and_dedupes() -> None:
    passages = [_passage("A"), _passage("B")]
    sources, invalid = resolve_sources(passages, ["K2", "k1", "K2", "K9", "abc", "3"])
    assert [s.label for s in sources] == ["K1", "K2"]
    assert invalid == ["K9", "abc", "3"]


def test_with_citations_replaces_trailing_section_only() -> None:
    source = CitedSource("K1", _passage("差旅規定", ordinal=2))
    original = "# 文件\n\n## 引用來源說明\n保留\n\n## 引用來源\n\n- 模型自己寫的\n"
    result = with_citations(original, [source])
    assert "模型自己寫的" not in result and "## 引用來源說明\n保留" in result
    assert result.count(CITATION_HEADING + "\n") == 1
    assert f"- [K1] 差旅規定（段落 3，文件 ID `{source.passage.document_id}`）" in result
    # 沒有有效來源：移除模型寫的區塊；原本沒有區塊就原樣不動
    assert "引用來源\n" not in with_citations(original, []).split("說明")[1]
    plain = "# 文件\n\n內容\n"
    assert with_citations(plain, []) == plain
    # 區塊後面還有別的章節時，不當成「末尾的引用區塊」
    middle = "## 引用來源\n\n- x\n\n## 附錄\n內容"
    assert with_citations(middle, []) == middle


def test_build_query_adds_summary_only_for_very_short_messages() -> None:
    summary = "設備借用系統。" * 60
    assert build_query("公司差旅規定是什麼", summary) == "公司差旅規定是什麼"
    short = build_query("好", summary)
    assert short.startswith("好\n") and len(short) == 2 + 200


# ---- Agent 流程 ----


async def test_hits_go_into_prompt_and_cited_sources_become_section_and_citations() -> None:
    first, second = _passage("差旅規定"), _passage("設備借用辦法", ordinal=0)
    fake = FakeProvider([_submit(cited_sources=["K2", "K7"]), _summary()])
    runtime = _runtime(fake, knowledge=[first, second])
    result = await run_requirement_agent(runtime)

    prompt = fake.requests[0].messages[0].content
    assert isinstance(prompt, str)
    assert f"[K1] 差旅規定（段落 2，文件 ID {first.document_id}）" in prompt
    assert f"[K2] 設備借用辦法（段落 1，文件 ID {second.document_id}）" in prompt
    assert "不要捏造來源" in prompt
    assert runtime.knowledge_queries == ["幫我建一套出差申請系統"]

    prd = runtime.documents[0].content
    assert prd is not None and prd.endswith(
        f"- [K2] 設備借用辦法（段落 1，文件 ID `{second.document_id}`）\n"
    )
    assert "差旅規定" not in prd  # 沒被引用的不列
    structured = runtime.documents[-1].structured
    assert structured is not None
    assert structured["citations"] == [
        {
            "document_id": str(second.document_id),
            "chunk_id": str(second.chunk_id),
            "title": "設備借用辦法",
        }
    ]
    assert result.data["knowledge_hits"] == 2 and len(result.data["citations"]) == 1
    assert any(e.get("reason") == "invalid_citation" for e in runtime.logs)
    assert "引用知識庫：1 份文件（設備借用辦法）" in runtime.posted[0]


async def test_no_hits_means_no_section_and_empty_citations() -> None:
    fake = FakeProvider([_submit(cited_sources=["K1"]), _summary()])
    runtime = _runtime(fake)
    await run_requirement_agent(runtime)
    prompt = fake.requests[0].messages[0].content
    assert isinstance(prompt, str) and "知識庫檢索結果" not in prompt
    assert all(CITATION_HEADING not in (d.content or "") for d in runtime.documents)
    structured = runtime.documents[-1].structured
    assert structured is not None and structured["citations"] == []


async def test_search_failure_is_only_a_warning() -> None:
    for error in (
        ProviderNotConfiguredError("沒有設定 embedding"),
        KnowledgeSearchError("X", "壞了"),
    ):
        runtime = _runtime(FakeProvider([_submit(), _summary()]), knowledge_error=error)
        result = await run_requirement_agent(runtime)
        assert result.data["version"] == 1 and result.data["knowledge_hits"] == 0
        [warning] = [e for e in runtime.logs if e["type"] == "warning"]
        assert warning["step"] == "retrieve" and warning["reason"] == "knowledge_search_failed"


async def test_qa_with_hits_replies_with_answer_and_sources() -> None:
    passage = _passage("差旅規定")
    fake = FakeProvider(
        [_answer(answerable=True, answer="住宿上限 2500 元 [K1]。", cited_sources=["K1"])]
    )
    runtime = _runtime(
        fake, messages=[ConversationMessage("user", "公司差旅規定是什麼")], knowledge=[passage]
    )
    result = await run_requirement_agent(runtime)
    [reply] = runtime.posted
    assert reply.startswith("住宿上限 2500 元 [K1]。")
    assert f"- [K1] 差旅規定（段落 2，文件 ID `{passage.document_id}`）" in reply
    assert runtime.documents == [] and len(fake.requests) == 1  # 沒有文件、沒有更新摘要
    assert result.data["mode"] == "qa" and result.data["answered"] is True
    assert result.data["citations"][0]["document_id"] == str(passage.document_id)
    # 純問答沒有需求文件：要求 worker 略過之後的架構設計與程式碼階段
    assert skips_remaining_stages(result.data)


async def test_qa_without_hits_replies_fixed_message_whatever_the_model_says() -> None:
    fake = FakeProvider([_answer(answerable=True, answer="大概 3000 元。", cited_sources=["K1"])])
    runtime = _runtime(fake, messages=[ConversationMessage("user", "公司差旅規定是什麼")])
    result = await run_requirement_agent(runtime)
    [reply] = runtime.posted
    assert NO_KNOWLEDGE_ANSWER in reply and "3000" not in reply and CITATION_HEADING not in reply
    assert result.data["answered"] is False and result.summary == NO_KNOWLEDGE_ANSWER


async def test_qa_answer_with_invalid_sources_is_retried_then_accepted() -> None:
    passage = _passage()
    fake = FakeProvider(
        [
            _answer(answerable=True, answer="2500 元。", cited_sources=["K5"]),
            _answer(answerable=True, answer="2500 元 [K1]。", cited_sources=["K1"]),
        ]
    )
    runtime = _runtime(
        fake, messages=[ConversationMessage("user", "公司差旅規定是什麼")], knowledge=[passage]
    )
    await run_requirement_agent(runtime)
    assert len(fake.requests) == 2 and "K5 不是檢索結果的編號" in str(fake.requests[1].messages[-1])
    assert "- [K1]" in runtime.posted[0]


async def test_resume_after_clarification_retrieves_again_with_latest_message() -> None:
    passage = _passage()
    ask = FakeStep.reply(
        "",
        tool_calls=[
            ("toolu_k", "ask_clarification", {"questions": ["要給誰用？"], "reason": "範圍"})
        ],
        input_tokens=300,
        output_tokens=50,
    )
    runtime = _runtime(
        FakeProvider([ask, _submit(cited_sources=["K1"]), _summary()]),
        knowledge=[passage],
        project_context=ProjectContext(),
    )
    first: Any = await run_requirement_agent(runtime)
    assert first.waiting_user and runtime.knowledge_queries == ["幫我建一套出差申請系統"]
    runtime.checkpoint = first.data["checkpoint"]
    await runtime.post_user_message("給全公司的員工，住宿上限依規定")
    await run_requirement_agent(runtime)
    assert runtime.knowledge_queries[-1] == "給全公司的員工，住宿上限依規定"
    assert runtime.documents[-1].structured is not None
    assert len(runtime.documents[-1].structured["citations"]) == 1
