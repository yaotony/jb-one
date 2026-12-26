"""知識文件切段（#70）：段長上限、重疊、句子邊界、token 估計（不需要服務）。"""

from __future__ import annotations

import itertools

import pytest

from app.services.knowledge_chunking import chunk_text, estimate_tokens


def test_estimate_tokens_counts_cjk_per_char_and_ascii_per_four() -> None:
    assert estimate_tokens("差旅規定") == 4
    assert estimate_tokens("abcd efgh") == 2
    assert estimate_tokens("住宿 2500 元") == 2 + 1 + 1
    assert estimate_tokens("   ") == 0


def test_short_text_is_one_chunk_and_blank_text_is_empty() -> None:
    chunks = chunk_text("出差前要填申請單。", max_tokens=100, overlap=10)
    assert [c.content for c in chunks] == ["出差前要填申請單。"]
    assert chunks[0].ordinal == 0 and chunks[0].token_estimate == 9
    assert chunk_text(" \n\n ", max_tokens=100, overlap=10) == []


def test_chunks_respect_limit_and_split_on_sentence_boundaries() -> None:
    sentence = "出差前要先填寫申請單並經主管核准。"  # 17 tokens
    text = "\n\n".join(sentence * 3 for _ in range(6))  # 每段落 51 tokens
    chunks = chunk_text(text, max_tokens=60, overlap=0)
    assert len(chunks) == 6
    for chunk in chunks:
        assert chunk.token_estimate <= 60
        assert chunk.content.endswith("。")
    assert [c.ordinal for c in chunks] == list(range(6))


def test_overlap_carries_whole_trailing_sentences() -> None:
    text = "".join(f"第{i}條規定內容在這裡。" for i in range(20))  # 每句約 10 tokens
    chunks = chunk_text(text, max_tokens=40, overlap=12)
    assert len(chunks) > 3
    for previous, current in itertools.pairwise(chunks):
        last_sentence = previous.content.split("。")[-2] + "。"
        assert current.content.startswith(last_sentence)
        assert current.token_estimate <= 40


def test_very_long_sentence_is_hard_split() -> None:
    text = "字" * 250
    chunks = chunk_text(text, max_tokens=100, overlap=0)
    assert [len(c.content) for c in chunks] == [100, 100, 50]


def test_invalid_overlap_is_rejected() -> None:
    with pytest.raises(ValueError):
        chunk_text("abc", max_tokens=10, overlap=10)
