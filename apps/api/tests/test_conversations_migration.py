"""migration 0004：conversations、messages、attachments 可升可降。"""

from __future__ import annotations

import pytest

# scratch_database 是拋棄式資料庫 fixture，pytest 依名稱從這個模組取用
from tests.conftest import alembic_args
from tests.test_migrations_and_seed import (  # noqa: F401
    _fetch,
    _ok,
    _tables,
    scratch_database,
)

pytestmark = pytest.mark.integration

NEW_TABLES = {"conversations", "messages", "attachments"}


async def test_conversations_migration_up_and_down(scratch_database: str) -> None:  # noqa: F811
    _ok(alembic_args("upgrade", "0003"), scratch_database)
    assert not NEW_TABLES & await _tables(scratch_database)

    _ok(alembic_args("upgrade", "0004"), scratch_database)
    assert await _tables(scratch_database) >= NEW_TABLES
    constraints = {
        row["conname"]
        for row in await _fetch(
            scratch_database,
            "SELECT conname FROM pg_constraint WHERE conrelid IN "
            "('conversations'::regclass, 'messages'::regclass, 'attachments'::regclass)",
        )
    }
    assert {
        "ck_conversations_status_valid",
        "ck_messages_role_valid",
        "fk_messages_conversation_id_conversations",
        "fk_attachments_message_id_messages",
    } <= constraints
    defaults = {
        row["column_name"]: row["column_default"]
        for row in await _fetch(
            scratch_database,
            "SELECT column_name, column_default FROM information_schema.columns "
            "WHERE table_name = 'messages'",
        )
    }
    assert defaults["attachments"] == "'[]'::jsonb"

    _ok(alembic_args("downgrade", "0003"), scratch_database)
    tables = await _tables(scratch_database)
    assert not NEW_TABLES & tables
    assert {"projects", "project_members"} <= tables

    _ok(alembic_args("upgrade", "head"), scratch_database)
    assert await _tables(scratch_database) >= NEW_TABLES
