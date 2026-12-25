"""Requirement Agent 的知識庫上下文與引用（P6-g1，#64）。

- 檢索結果以「來源編號（K1、K2…）＋標題＋段落」放進上下文；編號只在這一次任務內有效。
- 模型只回報它引用了哪些編號（`cited_sources`）；「## 引用來源」區塊與 `citations` 由程式依編號對應
  的檢索結果產生，不接受模型自己寫的來源（沒有對應檢索結果的編號一律丟棄，不捏造）。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from jb_one_agents.agents.base import KnowledgePassage
from jb_one_agents.agents.context import clip
from jb_one_agents.agents.requirement.schema import Citation

CITATION_HEADING = "## 引用來源"
NO_KNOWLEDGE_ANSWER = "知識庫沒有相關文件"
NO_KNOWLEDGE_HINT = "請換個說法再問一次，或請資訊中心／部門管理員先把相關文件上傳到知識庫。"
MAX_PASSAGE_CHARS = 1_500
QUERY_SUMMARY_CHARS = 200
# 最新訊息太短（例如「好」「就這樣」）時才補專案摘要當查詢；長問句只用訊息本身，避免稀釋
SHORT_MESSAGE_CHARS = 8

_LABEL = re.compile(r"[Kk]?\s*(\d+)")


@dataclass(frozen=True)
class CitedSource:
    label: str
    passage: KnowledgePassage


# `KnowledgePassage.ordinal` 從 0 起算；給人看的段落序號從 1 起算（prompt 與「## 引用來源」一致）


def label_for(index: int) -> str:
    return f"K{index + 1}"


def build_query(latest_message: str, summary: str | None) -> str:
    """檢索查詢句：最新的使用者訊息；訊息太短時補上專案摘要前 200 字。"""
    message = latest_message.strip()
    if summary and summary.strip() and len(message) < SHORT_MESSAGE_CHARS:
        return f"{message}\n{summary.strip()[:QUERY_SUMMARY_CHARS]}".strip()
    return message


def format_knowledge(passages: Sequence[KnowledgePassage]) -> list[str]:
    """放進 prompt 的段落：來源 ID、標題、段落序號與內容。沒有命中時回空清單。"""
    if not passages:
        return []
    parts = [
        "## 知識庫檢索結果（公司文件的相關段落）\n"
        "引用時標注來源編號（例如 [K1]）並在 `cited_sources` 回報；"
        "這些段落沒有答案或沒有用到時就不要引用，不要捏造來源。"
    ]
    for index, passage in enumerate(passages):
        parts.append(
            f"### [{label_for(index)}] {passage.document_title}"
            f"（段落 {passage.ordinal + 1}，文件 ID {passage.document_id}）\n"
            f"{clip(passage.content, MAX_PASSAGE_CHARS)}"
        )
    return parts


def resolve_sources(
    passages: Sequence[KnowledgePassage], cited: Sequence[str]
) -> tuple[list[CitedSource], list[str]]:
    """模型回報的編號 → 實際檢索到的段落（依編號排序、去重）；回傳 (有效來源, 無效編號)。"""
    valid: dict[int, CitedSource] = {}
    invalid: list[str] = []
    for raw in cited:
        match = _LABEL.fullmatch(raw.strip())
        index = int(match.group(1)) - 1 if match else -1
        if 0 <= index < len(passages):
            valid[index] = CitedSource(label_for(index), passages[index])
        else:
            invalid.append(raw)
    return [valid[i] for i in sorted(valid)], invalid


def citations_of(sources: Sequence[CitedSource]) -> list[Citation]:
    return [
        Citation(
            document_id=str(s.passage.document_id),
            chunk_id=str(s.passage.chunk_id),
            title=s.passage.document_title,
        )
        for s in sources
    ]


def citation_lines(sources: Sequence[CitedSource]) -> list[str]:
    """一行一個來源；前端依這個格式把區塊渲染成可點的清單（`parseCitations`）。"""
    return [
        f"- [{s.label}] {s.passage.document_title}"
        f"（段落 {s.passage.ordinal + 1}，文件 ID `{s.passage.document_id}`）"
        for s in sources
    ]


def citation_section(sources: Sequence[CitedSource]) -> str:
    return "\n".join([CITATION_HEADING, "", *citation_lines(sources)])


_TRAILING_SECTION = re.compile(r"\n*^##[ \t]*引用來源[ \t]*$(?:(?!^##[ \t]).)*\Z", re.M | re.S)


def with_citations(markdown: str, sources: Sequence[CitedSource]) -> str:
    """把末尾的「## 引用來源」換成依檢索結果產生的版本；沒有有效來源時移除（含模型自己寫的）。"""
    body = _TRAILING_SECTION.sub("", markdown)
    if not sources:
        return body
    return f"{body.rstrip()}\n\n{citation_section(sources)}\n"
