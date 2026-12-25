"""七個內建角色 × 知識庫端點（#70）：檢索人人可用；管理端點只有 System Admin、IT Admin、
Department Admin（本部門）；Department Admin 對別部門文件一律 404、指定別部門 403。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from app.core.permissions import DEPARTMENT_ADMIN, IT_ADMIN, ROLES, SYSTEM_ADMIN
from jb_one_llm.testing import FakeEmbeddingProvider
from tests.admin_helpers import create_department
from tests.conftest import ClientFactory
from tests.knowledge_helpers import DOCUMENTS, KNOWLEDGE, SEARCH, knowledge_worker
from tests.project_helpers import Actor, create_user_in, sign_in

pytestmark = pytest.mark.integration

MANAGERS = {SYSTEM_ADMIN, IT_ADMIN, DEPARTMENT_ADMIN}
Call = Callable[[Actor, str], Awaitable[httpx.Response]]


def _upload(actor: Actor, department_id: str) -> Awaitable[httpx.Response]:
    return actor.client.post(
        DOCUMENTS,
        headers=actor.headers,
        files={"file": ("m.md", "權限矩陣測試文件".encode(), "text/markdown")},
        data={"title": "矩陣", "classification": "public", "department_id": department_id},
    )


async def test_knowledge_permission_matrix(
    migrated_database: str, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> None:
    db = migrated_database
    home = await create_department(db, label="kmh")
    elsewhere = await create_department(db, label="kme")
    fake = FakeEmbeddingProvider()

    def configure(app: FastAPI) -> None:
        app.state.ai_gateway.set_embedding_provider(fake)

    async with make_auth_client(configure=configure, knowledge_root=str(tmp_path)) as client:
        owner = await sign_in(client, await create_user_in(db, home.id, IT_ADMIN))
        with knowledge_worker(fake, database_url=db, redis_url=redis_url, knowledge_root=tmp_path):
            created = await _upload(owner, str(home.id))
            assert created.status_code == 201, created.text
            home_doc = created.json()["data"]["id"]
            other = await _upload(owner, str(elsewhere.id))
            other_doc = other.json()["data"]["id"]

            for role in ROLES:
                actor = await sign_in(client, await create_user_in(db, home.id, role.code))
                allowed = role.code in MANAGERS
                search = await actor.post(SEARCH, {"query": "權限矩陣"})
                assert search.status_code == 200, (role.code, search.text)

                responses = {
                    "options": await actor.get(f"{KNOWLEDGE}/options"),
                    "list": await actor.get(DOCUMENTS),
                    "stats": await actor.get(f"{KNOWLEDGE}/stats"),
                    "get": await actor.get(f"{DOCUMENTS}/{home_doc}"),
                    "patch": await actor.patch(f"{DOCUMENTS}/{home_doc}", {"title": "改"}),
                    "reprocess": await actor.post(f"{DOCUMENTS}/{home_doc}/reprocess", {}),
                    "upload": await _upload(actor, str(home.id)),
                }
                for name, response in responses.items():
                    expected = (201 if name == "upload" else 200) if allowed else 403
                    assert response.status_code == expected, (role.code, name, response.text)
                    if not allowed:
                        assert response.json()["error"]["code"] == "FORBIDDEN"

                if role.code == DEPARTMENT_ADMIN:
                    assert (await actor.get(f"{DOCUMENTS}/{other_doc}")).status_code == 404
                    assert (await actor.delete(f"{DOCUMENTS}/{other_doc}")).status_code == 404
                    assert (await _upload(actor, str(elsewhere.id))).status_code == 403
                    assert (await _upload(actor, "")).status_code == 403
                elif role.code in MANAGERS:
                    assert (await actor.get(f"{DOCUMENTS}/{other_doc}")).status_code == 200

            # 刪除放最後（之前的 GET／PATCH 需要文件存在）
            assert (await owner.delete(f"{DOCUMENTS}/{home_doc}")).status_code == 200
