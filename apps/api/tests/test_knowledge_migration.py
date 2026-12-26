"""migration 0019 可升可降：pgvector、知識庫兩張表、HNSW 與一般索引、llm_calls.call_type。"""

from __future__ import annotations

import asyncpg
import pytest

from tests.conftest import alembic_args, run_tool
from tests.test_agents_migration_seed import _execute, _fetch, _ok, _tables, scratch_database

pytestmark = pytest.mark.integration

__all__ = ["scratch_database"]


async def _indexes(url: str, table: str) -> dict[str, str]:
    rows = await _fetch(
        url,
        f"SELECT indexname, indexdef FROM pg_indexes WHERE tablename = '{table}'",  # noqa: S608
    )
    return {row["indexname"]: row["indexdef"] for row in rows}


async def test_migration_0019_upgrades_and_downgrades(scratch_database: str) -> None:
    url = scratch_database
    _ok(alembic_args("upgrade", "0018"), url)
    assert "knowledge_documents" not in await _tables(url)
    _ok(alembic_args("upgrade", "head"), url)

    assert {"knowledge_documents", "knowledge_chunks"} <= await _tables(url)
    extensions = {row["extname"] for row in await _fetch(url, "SELECT extname FROM pg_extension")}
    assert "vector" in extensions

    chunk_indexes = await _indexes(url, "knowledge_chunks")
    assert (
        "USING hnsw (embedding vector_cosine_ops)"
        in chunk_indexes["ix_knowledge_chunks_embedding_hnsw"]
    )
    assert "ix_knowledge_chunks_document_id" in chunk_indexes
    assert "ix_knowledge_documents_department_id_status" in await _indexes(
        url, "knowledge_documents"
    )
    [dims] = await _fetch(
        url,
        "SELECT atttypmod FROM pg_attribute "
        "WHERE attrelid = 'knowledge_chunks'::regclass AND attname = 'embedding'",
    )
    assert dims["atttypmod"] == 1024

    [column] = await _fetch(
        url,
        "SELECT column_default FROM information_schema.columns "
        "WHERE table_name = 'llm_calls' AND column_name = 'call_type'",
    )
    assert "completion" in column["column_default"]
    with pytest.raises(asyncpg.CheckViolationError):
        await _execute(
            url,
            "INSERT INTO knowledge_documents (title, filename, classification, file_path, "
            "mime_type, size_bytes) VALUES ('x', 'x.md', 'secret', 'a/b', 'text/plain', 1)",
        )

    _ok(alembic_args("downgrade", "0018"), url)
    tables = await _tables(url)
    assert "knowledge_documents" not in tables and "knowledge_chunks" not in tables
    assert not await _fetch(
        url,
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'llm_calls' AND column_name = 'call_type'",
    )
    _ok(alembic_args("upgrade", "head"), url)


async def test_migration_0019_uses_configured_dimensions(scratch_database: str) -> None:
    url = scratch_database
    result = run_tool(alembic_args("upgrade", "head"), url, AI_EMBEDDING_DIMENSIONS="512")
    assert result.returncode == 0, result.stderr
    [dims] = await _fetch(
        url,
        "SELECT atttypmod FROM pg_attribute "
        "WHERE attrelid = 'knowledge_chunks'::regclass AND attname = 'embedding'",
    )
    assert dims["atttypmod"] == 512
