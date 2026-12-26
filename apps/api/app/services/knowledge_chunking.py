"""知識文件切段（P6-f，#70）：和資料庫無關，方便單元測試。

- Token 估計：中日韓文字（含全形標點）每字 1 token；其他非空白字元每 4 個算 1 token（無條件進位）。
  只用來控制段長，不必和供應商的計費 token 完全一致。
- 切段：先依空白行分段落；段落超過上限再依句子（。！？；!?; 與換行、英文句點後的空白）切；
  單句仍超過上限就依字數硬切。之後把這些單位依序裝進段落，每段不超過 `max_tokens`；
  開新段時帶上前一段尾端總和不超過 `overlap` 的完整單位作為重疊（不切斷句子）。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

_CJK = re.compile(r"[⺀-〿぀-ヿ㐀-䶿一-鿿豈-﫿＀-￯]")
_PARAGRAPH_BREAK = re.compile(r"\n\s*\n")
# 句子邊界：中文句末標點之後、英文句末標點＋空白之後、單一換行之後（切點不吃掉任何字元）
_SENTENCE_BREAK = re.compile(r"(?<=[。！？；])|(?<=[.!?;])(?=\s)|(?<=\n)")


def estimate_tokens(text: str) -> int:
    cjk = len(_CJK.findall(text))
    other = sum(1 for ch in text if not ch.isspace()) - cjk
    return cjk + math.ceil(max(other, 0) / 4)


@dataclass(frozen=True)
class TextChunk:
    ordinal: int
    content: str
    token_estimate: int


@dataclass(frozen=True)
class _Unit:
    text: str
    tokens: int
    paragraph_start: bool


def _hard_split(text: str, max_tokens: int) -> list[str]:
    pieces: list[str] = []
    current = ""
    for ch in text:
        if current and estimate_tokens(current + ch) > max_tokens:
            pieces.append(current)
            current = ""
        current += ch
    if current:
        pieces.append(current)
    return pieces


def _units(text: str, max_tokens: int) -> list[_Unit]:
    units: list[_Unit] = []
    for paragraph in _PARAGRAPH_BREAK.split(text.replace("\r\n", "\n").replace("\r", "\n")):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        tokens = estimate_tokens(paragraph)
        if tokens <= max_tokens:
            units.append(_Unit(paragraph, tokens, True))
            continue
        first = True
        for sentence in _SENTENCE_BREAK.split(paragraph):
            if not sentence.strip():
                continue
            pieces = (
                [sentence]
                if estimate_tokens(sentence) <= max_tokens
                else _hard_split(sentence, max_tokens)
            )
            for piece in pieces:
                units.append(_Unit(piece, estimate_tokens(piece), first))
                first = False
    return units


def _join(units: list[_Unit]) -> str:
    parts: list[str] = []
    for index, unit in enumerate(units):
        if index and unit.paragraph_start:
            parts.append("\n\n")
        parts.append(unit.text)
    return "".join(parts).strip()


def chunk_text(text: str, *, max_tokens: int, overlap: int) -> list[TextChunk]:
    """把全文切成段落；空白文字回空清單。`overlap` 必須小於 `max_tokens`。"""
    if max_tokens <= 0 or overlap < 0 or overlap >= max_tokens:
        raise ValueError("max_tokens 必須大於 0，overlap 必須介於 0 與 max_tokens 之間")
    groups: list[list[_Unit]] = []
    current: list[_Unit] = []
    current_tokens = 0
    for unit in _units(text, max_tokens):
        if current and current_tokens + unit.tokens > max_tokens:
            groups.append(current)
            carry: list[_Unit] = []
            carried = 0
            for previous in reversed(current):
                if carried + previous.tokens > overlap:
                    break
                carry.insert(0, previous)
                carried += previous.tokens
            if carried + unit.tokens > max_tokens:
                carry, carried = [], 0
            current, current_tokens = carry, carried
        current.append(unit)
        current_tokens += unit.tokens
    if current:
        groups.append(current)

    chunks: list[TextChunk] = []
    for group in groups:
        content = _join(group)
        if content:
            chunks.append(TextChunk(len(chunks), content, estimate_tokens(content)))
    return chunks
