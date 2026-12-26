"""換金鑰：rekey 服務、腳本結束碼與輸出、換完拿掉舊金鑰後 resolve 仍可用。

在獨立的 scratch 資料庫執行（rekey 會處理整張表，不能和其他測試共用資料）。
"""

from __future__ import annotations

import base64
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.database import create_engine, create_session_factory
from app.main import create_app
from app.models import ExternalConnection, ExternalConnectionProject
from app.services.integration_crypto import CredentialCipher, rekey_connections
from tests.conftest import (
    REPO_ROOT,
    SEED_SCRIPT,
    TEST_INTERNAL_SECRET,
    alembic_args,
    build_settings,
    create_user,
    run_tool,
)
from tests.integration_helpers import create_project_row, sign
from tests.test_agents_migration_seed import scratch_database

pytestmark = pytest.mark.integration

__all__ = ["scratch_database"]

REKEY_SCRIPT = REPO_ROOT / "scripts" / "integrations-rekey.py"
KEY_A = bytes(range(32))
KEY_B = bytes(range(32, 64))
KEY_C = bytes(range(64, 96))


def b64(key: bytes) -> str:
    return base64.b64encode(key).decode()


@pytest.fixture
async def scratch(scratch_database: str) -> AsyncIterator[str]:
    for args in (alembic_args("upgrade", "head"), [str(SEED_SCRIPT)]):
        result = run_tool(args, scratch_database)
        assert result.returncode == 0, result.stderr
    yield scratch_database


@asynccontextmanager
async def sessions(url: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_engine(url)
    try:
        yield create_session_factory(engine)
    finally:
        await engine.dispose()


async def add_connections(
    url: str, cipher: CredentialCipher, secrets: list[str], *, project: uuid.UUID | None = None
) -> list[uuid.UUID]:
    ids: list[uuid.UUID] = []
    async with sessions(url) as factory, factory() as session:
        for index, secret in enumerate(secrets):
            connection_id = uuid.uuid4()
            ids.append(connection_id)
            session.add(
                ExternalConnection(
                    id=connection_id,
                    name=f"rekey-{index}-{uuid.uuid4().hex[:6]}",
                    type="http",
                    config={"base_url": "https://api.example.com", "auth_mode": "bearer"},
                    encrypted_credentials=cipher.encrypt(
                        {"secret": secret}, connection_id=connection_id
                    ),
                    credential_hint="****" + secret[-4:],
                )
            )
        await session.flush()
        if project is not None:
            for connection_id in ids:
                session.add(
                    ExternalConnectionProject(connection_id=connection_id, project_id=project)
                )
        await session.commit()
    return ids


async def tokens(url: str) -> dict[uuid.UUID, str]:
    async with sessions(url) as factory, factory() as session:
        rows = await session.execute(
            select(ExternalConnection.id, ExternalConnection.encrypted_credentials)
        )
        return {row_id: str(token) for row_id, token in rows.all()}


async def test_rekey_moves_everything_to_current_key_and_is_idempotent(scratch: str) -> None:
    old = CredentialCipher(KEY_A)
    new = CredentialCipher(KEY_B, previous=[KEY_A])
    secrets = ["secret-one-AAAA", "secret-two-BBBB", "secret-three-CCCC"]
    ids = await add_connections(scratch, old, secrets)
    before = await tokens(scratch)

    async with sessions(scratch) as factory:
        dry = await rekey_connections(factory, new, dry_run=True)
        assert (dry.total, dry.rekeyed, dry.skipped, dry.failed_ids) == (3, 3, 0, [])
        assert await tokens(scratch) == before  # dry-run 不寫入

        report = await rekey_connections(factory, new, batch_size=2)
        assert (report.total, report.rekeyed, report.skipped, report.failed_ids) == (3, 3, 0, [])

        again = await rekey_connections(factory, new)
        assert (again.total, again.rekeyed, again.skipped, again.failed_ids) == (3, 0, 3, [])

    after = await tokens(scratch)
    only_new = CredentialCipher(KEY_B)  # 拿掉 previous 之後仍解得開
    for connection_id, secret in zip(ids, secrets, strict=True):
        assert after[connection_id] != before[connection_id]
        assert new.is_current(after[connection_id])
        assert only_new.decrypt(after[connection_id], connection_id=connection_id) == {
            "secret": secret
        }


async def test_rekey_skips_undecryptable_rows_and_finishes_the_rest(scratch: str) -> None:
    good = await add_connections(scratch, CredentialCipher(KEY_A), ["good-secret-1111"])
    bad = await add_connections(scratch, CredentialCipher(KEY_C), ["bad-secret-2222"])
    new = CredentialCipher(KEY_B, previous=[KEY_A])
    async with sessions(scratch) as factory:
        report = await rekey_connections(factory, new, batch_size=1)
    assert report.rekeyed == 1
    assert report.failed_ids == bad
    after = await tokens(scratch)
    assert new.is_current(after[good[0]])
    assert not new.is_current(after[bad[0]])


async def test_resolve_still_works_after_rekey_without_previous_key(
    scratch: str, redis_url: str
) -> None:
    admin = await create_user(scratch)
    project = await create_project_row(scratch, admin)
    [connection_id] = await add_connections(
        scratch, CredentialCipher(KEY_A), ["resolve-secret-9999"], project=project
    )
    async with sessions(scratch) as factory:
        await rekey_connections(factory, CredentialCipher(KEY_B, previous=[KEY_A]))

    app = create_app(
        build_settings(
            scratch,
            redis_url,
            integrations_encryption_key=b64(KEY_B),
            integrations_encryption_key_previous=None,
        )
    )
    stamp = int(time.time())
    headers = {
        "X-JB-Internal-Timestamp": str(stamp),
        "X-JB-Project-Id": str(project),
        "X-JB-Internal-Signature": sign(TEST_INTERNAL_SECRET, stamp, connection_id, project),
    }
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            response = await client.post(
                f"/api/v1/integrations/connections/{connection_id}/resolve", headers=headers
            )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["credentials"] == {"secret": "resolve-secret-9999"}


async def test_script_rekeys_and_never_prints_keys(scratch: str) -> None:
    await add_connections(
        scratch, CredentialCipher(KEY_A), ["s1-AAAA1111", "s2-BBBB2222", "s3-CCCC3333"]
    )
    env = {
        "INTEGRATIONS_ENCRYPTION_KEY": b64(KEY_B),
        "INTEGRATIONS_ENCRYPTION_KEY_PREVIOUS": b64(KEY_A),
    }
    dry = run_tool([str(REKEY_SCRIPT), "--dry-run"], scratch, **env)
    assert dry.returncode == 0, dry.stderr
    assert "total=3 rekeyed=3 skipped=0 failed=0" in dry.stdout

    result = run_tool([str(REKEY_SCRIPT), "--batch-size", "2"], scratch, **env)
    assert result.returncode == 0, result.stderr
    assert "total=3 rekeyed=3 skipped=0 failed=0" in result.stdout
    again = run_tool([str(REKEY_SCRIPT)], scratch, **env)
    assert again.returncode == 0
    assert "total=3 rekeyed=0 skipped=3 failed=0" in again.stdout

    for output in (
        dry.stdout + dry.stderr,
        result.stdout + result.stderr,
        again.stdout + again.stderr,
    ):
        for key in (KEY_A, KEY_B):
            assert b64(key) not in output
            assert key.hex() not in output
        assert "s1-AAAA1111" not in output


async def test_script_exit_codes_for_missing_key_and_unreadable_rows(scratch: str) -> None:
    missing = run_tool([str(REKEY_SCRIPT)], scratch, INTEGRATIONS_ENCRYPTION_KEY="")
    assert missing.returncode == 2
    assert "INTEGRATIONS_ENCRYPTION_KEY" in missing.stderr

    invalid = run_tool([str(REKEY_SCRIPT)], scratch, INTEGRATIONS_ENCRYPTION_KEY="not-a-key-at-all")
    assert invalid.returncode == 2
    assert "not-a-key-at-all" not in invalid.stderr + invalid.stdout

    await add_connections(scratch, CredentialCipher(KEY_A), ["ok-secret-1234"])
    [bad] = await add_connections(scratch, CredentialCipher(KEY_C), ["bad-secret-5678"])
    result = run_tool(
        [str(REKEY_SCRIPT)],
        scratch,
        INTEGRATIONS_ENCRYPTION_KEY=b64(KEY_B),
        INTEGRATIONS_ENCRYPTION_KEY_PREVIOUS=b64(KEY_A),
    )
    assert result.returncode == 1
    assert "rekeyed=1" in result.stdout
    assert "failed=1" in result.stdout
    assert f"failed_id={bad}" in result.stdout
    assert b64(KEY_C) not in result.stdout + result.stderr
