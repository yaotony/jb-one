"""知識庫 API（#70）：上傳 → worker（eager）切段與 embedding → 可檢索；部門範圍、停用、刪除、
分級不送雲端、更新版本、失敗重試、Department Admin 範圍、命中統計、稽核、llm_calls。"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.permissions import AUDITOR, DEPARTMENT_ADMIN, GENERAL_USER, IT_ADMIN
from app.models import AuditLog, LlmCall
from jb_one_llm.testing import FakeEmbeddingProvider, FakeStep
from tests.admin_helpers import create_department
from tests.conftest import ClientFactory
from tests.knowledge_helpers import (
    BLOCKED,
    DOCUMENTS,
    KNOWLEDGE,
    KnowledgeWorld,
    knowledge_worker,
)
from tests.project_helpers import create_user_in, sign_in
from tests.task_helpers import capture_app

pytestmark = pytest.mark.integration

TRAVEL = "差旅規定：出差住宿每晚上限 2500 元，交通費實報實銷，出差前要填寫申請單並經主管核准。"
EQUIPMENT = "資訊設備借用流程：筆電與投影機借用需填寫借用單，歸還時由資訊中心點收。"


@pytest.fixture
async def world(
    migrated_database: str, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> AsyncIterator[KnowledgeWorld]:
    db = migrated_database
    dept_a = await create_department(db, label="ka")
    dept_a1 = await create_department(db, parent_id=dept_a.id, label="ka1")
    dept_b = await create_department(db, label="kb")
    other = await create_department(db, label="kit")
    fake = FakeEmbeddingProvider()
    apps: list[FastAPI] = []

    def configure(app: FastAPI) -> None:
        app.state.ai_gateway.set_embedding_provider(fake)

    async with make_auth_client(
        configure=capture_app(apps, configure),
        knowledge_root=str(tmp_path),
        knowledge_cloud_blocked_classifications=BLOCKED,
    ) as client:
        actors = {
            "it_admin": await sign_in(client, await create_user_in(db, other.id, IT_ADMIN)),
            "dept_admin_a": await sign_in(
                client, await create_user_in(db, dept_a.id, DEPARTMENT_ADMIN)
            ),
            "user_a": await sign_in(client, await create_user_in(db, dept_a.id, GENERAL_USER)),
            "user_a1": await sign_in(client, await create_user_in(db, dept_a1.id, GENERAL_USER)),
            "user_b": await sign_in(client, await create_user_in(db, dept_b.id, GENERAL_USER)),
            "auditor": await sign_in(client, await create_user_in(db, dept_b.id, AUDITOR)),
        }
        world = KnowledgeWorld(
            database_url=db,
            root=tmp_path,
            app=apps[0],
            fake=fake,
            dept_a=dept_a,
            dept_a1=dept_a1,
            dept_b=dept_b,
            actors=actors,
            **actors,
        )
        with knowledge_worker(fake, database_url=db, redis_url=redis_url, knowledge_root=tmp_path):
            yield world


def _unique(label: str) -> str:
    return f"{label}-{uuid.uuid4().hex[:8]}"


async def test_upload_processes_and_search_ranks_similar_text_first(world: KnowledgeWorld) -> None:
    tag = uuid.uuid4().hex[:8]
    travel_title, equipment_title = _unique("差旅規定"), _unique("設備借用")
    travel = await world.upload_ok(
        title=travel_title, text=f"{tag} {TRAVEL}\n\n承辦人身分證 A123456789。"
    )
    equipment = await world.upload_ok(
        title=equipment_title, text=f"{tag} {EQUIPMENT}", filename="eq.txt", mime="text/plain"
    )

    assert travel["processing_status"] == "ready", travel
    assert travel["chunk_count"] >= 1 and travel["indexed_version"] == 1
    assert travel["searchable"] and travel["ai_usable"] and travel["department_id"] is None
    assert equipment["mime_type"] == "text/plain"
    # 送到 embedding 供應商的是遮罩後文字；資料庫保留原文段落（內部使用）
    assert all("A123456789" not in text for text in world.fake.texts)
    assert any("[身分證]" in text for text in world.fake.texts)

    hits = await world.search(world.user_b, f"{tag} 出差住宿每晚上限多少", limit=20)
    titles = [hit["document_title"] for hit in hits]
    # 共用測試庫可能殘留其他測試的文件，只要求相關文件排在不相關文件前面
    assert travel_title in titles
    if equipment_title in titles:
        assert titles.index(travel_title) < titles.index(equipment_title)
    top = hits[titles.index(travel_title)]
    assert top["document_id"] == travel["id"] and top["chunk_id"]
    assert top["classification"] == "internal" and 0 < top["score"] <= 1
    assert "2500" in top["content"]

    after = await world.document(travel["id"])
    assert after["hit_count"] == 1 and after["last_hit_at"] is not None

    stats = (await world.it_admin.get(f"{KNOWLEDGE}/stats")).json()["data"]
    # 共用測試資料庫裡可能已有其他文件，只檢查排序與上限
    counts = [doc["hit_count"] for doc in stats["top_documents"]]
    assert counts == sorted(counts, reverse=True) and 0 < len(counts) <= 10
    assert stats["total_documents"] >= 2

    # llm_calls：文件處理與檢索都記一筆 embedding（只有雜湊，沒有原文欄位）
    rows = await world.scalar(
        select(func.count())
        .select_from(LlmCall)
        .where(LlmCall.call_type == "embedding", LlmCall.user_id == world.user_b.id)
    )
    assert rows == 1
    uploader_calls = await world.scalar(
        select(func.count())
        .select_from(LlmCall)
        .where(
            LlmCall.call_type == "embedding",
            LlmCall.user_id == world.it_admin.id,
            LlmCall.output_tokens == 0,
            LlmCall.status == "succeeded",
        )
    )
    assert uploader_calls >= 2
    masked = await world.scalar(
        select(LlmCall.masked_hits)
        .where(LlmCall.call_type == "embedding", LlmCall.user_id == world.it_admin.id)
        .order_by(LlmCall.created_at)
        .limit(1)
    )
    assert masked == {"national_id": 1}


async def test_department_scope_filters_search_in_sql(world: KnowledgeWorld) -> None:
    tag = uuid.uuid4().hex[:6]
    company = await world.upload_ok(title=f"全公司-{tag}", text=f"{tag} 全公司請假規定")
    doc_a = await world.upload_ok(
        title=f"A-{tag}", text=f"{tag} A 部門採購規定", department=world.dept_a
    )
    doc_a1 = await world.upload_ok(
        title=f"A1-{tag}", text=f"{tag} A1 小組值班規定", department=world.dept_a1
    )
    doc_b = await world.upload_ok(
        title=f"B-{tag}", text=f"{tag} B 部門加班規定", department=world.dept_b
    )

    async def visible(actor_name: str) -> set[str]:
        hits = await world.search(world.actors[actor_name], f"{tag} 規定", limit=20)
        return {hit["document_id"] for hit in hits} & {
            company["id"],
            doc_a["id"],
            doc_a1["id"],
            doc_b["id"],
        }

    assert await visible("user_a") == {company["id"], doc_a["id"], doc_a1["id"]}
    assert await visible("user_a1") == {company["id"], doc_a1["id"]}
    assert await visible("user_b") == {company["id"], doc_b["id"]}
    # Auditor 依一般規則（自己部門 B＋全公司）；IT Admin 看全部
    assert await visible("auditor") == {company["id"], doc_b["id"]}
    assert await visible("it_admin") == {company["id"], doc_a["id"], doc_a1["id"], doc_b["id"]}


async def test_disable_enable_and_soft_delete(world: KnowledgeWorld) -> None:
    title = _unique("停用測試")
    doc = await world.upload_ok(title=title, text=f"{title} {TRAVEL}")
    path = f"{DOCUMENTS}/{doc['id']}"
    assert title in await world.hit_titles(world.user_a, f"{title} 出差住宿上限", limit=20)

    disabled = await world.it_admin.patch(path, {"status": "disabled"})
    assert disabled.status_code == 200 and disabled.json()["data"]["searchable"] is False
    assert title not in await world.hit_titles(world.user_a, f"{title} 出差住宿上限", limit=20)
    assert await world.chunk_count(doc["id"]) > 0  # 停用不刪向量

    assert (await world.it_admin.patch(path, {"status": "active"})).status_code == 200
    assert title in await world.hit_titles(world.user_a, f"{title} 出差住宿上限", limit=20)

    deleted = await world.it_admin.delete(path)
    assert deleted.status_code == 200
    assert deleted.json()["data"]["status"] == "deleted"
    assert await world.chunk_count(doc["id"]) == 0
    assert title not in await world.hit_titles(world.user_a, f"{title} 出差住宿上限", limit=20)
    assert (await world.it_admin.get(path)).status_code == 404
    listed = (await world.it_admin.get(DOCUMENTS, page_size=100, q=title)).json()
    assert listed["data"] == [] and listed["meta"]["total"] == 0
    assert (await world.it_admin.patch(path, {"status": "active"})).status_code == 404

    actions = await _audit_actions(world, doc["id"])
    assert actions >= {
        "knowledge_document.uploaded",
        "knowledge_document.disabled",
        "knowledge_document.enabled",
        "knowledge_document.deleted",
    }


async def test_cloud_blocked_classification_has_no_vectors(world: KnowledgeWorld) -> None:
    title = _unique("機密規範")
    calls_before = world.fake.calls
    doc = await world.upload_ok(
        title=title, text=f"{title} {TRAVEL}", classification="confidential"
    )
    assert doc["processing_status"] == "ready"
    assert doc["chunk_count"] == 0 and doc["indexed_version"] is None
    assert (
        doc["ai_usable"] is False and doc["searchable"] is False and doc["cloud_allowed"] is False
    )
    assert world.fake.calls == calls_before  # 沒有送雲端
    assert await world.chunk_count(doc["id"]) == 0
    assert title not in await world.hit_titles(world.it_admin, f"{title} 出差住宿上限", limit=20)

    path = f"{DOCUMENTS}/{doc['id']}"
    allowed = await world.it_admin.patch(path, {"classification": "internal"})
    assert allowed.status_code == 200, allowed.text
    reprocessed = await world.document(doc["id"])
    assert reprocessed["ai_usable"] is True and reprocessed["chunk_count"] > 0
    assert title in await world.hit_titles(world.user_b, f"{title} 出差住宿上限", limit=20)

    blocked = await world.it_admin.patch(path, {"classification": "confidential"})
    data = blocked.json()["data"]
    assert data["ai_usable"] is False and data["chunk_count"] == 0
    assert await world.chunk_count(doc["id"]) == 0
    assert title not in await world.hit_titles(world.user_b, f"{title} 出差住宿上限", limit=20)
    assert "knowledge_document.classification_changed" in await _audit_actions(world, doc["id"])

    options = (await world.it_admin.get(f"{KNOWLEDGE}/options")).json()["data"]
    assert options["cloud_blocked_classifications"] == ["confidential"]
    assert options["allow_company_wide"] is True
    assert ".png" not in options["accepted_extensions"]


async def test_new_version_replaces_chunks_after_ready(world: KnowledgeWorld) -> None:
    title = _unique("版本測試")
    doc = await world.upload_ok(title=title, text=f"{title} 舊版：住宿每晚上限 2000 元。")
    path = f"{DOCUMENTS}/{doc['id']}"

    # 先不處理：新版處理完成前，檢索仍用舊版段落
    world.app.state.enqueue_knowledge_document = lambda document_id, version: None
    pending = await world.it_admin.client.post(
        f"{path}/versions",
        headers=world.it_admin.headers,
        files={
            "file": ("v2.md", f"{title} 新版：住宿每晚上限 3000 元。".encode(), "text/markdown")
        },
    )
    assert pending.status_code == 200, pending.text
    data = pending.json()["data"]
    assert data["version"] == 2 and data["indexed_version"] == 1
    assert data["processing_status"] == "pending" and data["filename"] == "v2.md"
    hits = [
        h
        for h in await world.search(world.user_a, f"{title} 住宿每晚上限", limit=20)
        if h["document_id"] == doc["id"]
    ]
    assert hits and all("2000" in h["content"] and h["document_version"] == 1 for h in hits)

    del world.app.state.enqueue_knowledge_document  # 之後走 Celery（eager）
    retried = await world.it_admin.post(f"{path}/reprocess", {})
    assert retried.status_code == 200
    ready = await world.document(doc["id"])
    assert ready["processing_status"] == "ready" and ready["indexed_version"] == 2
    assert await world.chunk_versions(doc["id"]) == [2] * ready["chunk_count"]
    hits = [
        h
        for h in await world.search(world.user_a, f"{title} 住宿每晚上限", limit=20)
        if h["document_id"] == doc["id"]
    ]
    assert hits and all("3000" in h["content"] for h in hits)
    actions = await _audit_actions(world, doc["id"])
    assert {
        "knowledge_document.version_uploaded",
        "knowledge_document.reprocess_requested",
    } <= actions


async def test_failure_is_visible_and_reprocess_recovers(world: KnowledgeWorld) -> None:
    world.fake.script.append(FakeStep.error(400))
    doc = await world.upload_ok(title=_unique("失敗測試"), text=TRAVEL)
    assert doc["processing_status"] == "failed"
    assert doc["processing_error"] and "拒絕" in doc["processing_error"]
    assert doc["searchable"] is False

    retried = await world.it_admin.post(f"{DOCUMENTS}/{doc['id']}/reprocess", {})
    assert retried.status_code == 200
    ready = await world.document(doc["id"])
    assert ready["processing_status"] == "ready" and ready["processing_error"] is None

    empty = await world.upload_ok(title=_unique("空白"), text="   \n\n  ")
    assert empty["processing_status"] == "failed"
    assert "沒有可抽取的文字" in empty["processing_error"]

    failed_list = await world.it_admin.get(DOCUMENTS, processing_status="failed", page_size=100)
    assert empty["id"] in {item["id"] for item in failed_list.json()["data"]}


async def test_upload_validation(world: KnowledgeWorld) -> None:
    png = await world.upload(filename="a.png", content=b"\x89PNG\r\n\x1a\n0000", mime="image/png")
    assert png.status_code == 422 and "知識庫只接受" in png.json()["error"]["message"]
    fake_pdf = await world.upload(filename="a.pdf", content=b"not a pdf", mime="application/pdf")
    assert fake_pdf.status_code == 422
    empty = await world.upload(filename="a.md", content=b"")
    assert empty.status_code == 422
    bad_dept = await world.upload(department=None, classification="secret")
    assert bad_dept.status_code == 422
    missing = await world.it_admin.client.post(
        DOCUMENTS,
        headers=world.it_admin.headers,
        files={"file": ("a.md", b"x", "text/markdown")},
        data={"title": "x", "classification": "public", "department_id": str(uuid.uuid4())},
    )
    assert missing.status_code == 422
    # 驗證失敗的上傳不留下檔案
    assert [path for path in world.root.rglob("*") if path.is_file()] == []


async def test_department_admin_scope(world: KnowledgeWorld) -> None:
    admin = world.dept_admin_a
    company = await world.upload_ok(title=_unique("全公司"), text=TRAVEL)
    doc_b = await world.upload_ok(title=_unique("B文件"), text=TRAVEL, department=world.dept_b)

    own = await world.upload_ok(
        admin, title=_unique("A1文件"), text=TRAVEL, department=world.dept_a1
    )
    assert own["department_id"] == str(world.dept_a1.id) and own["created_by"] == str(admin.id)

    assert (await world.upload(admin, department=world.dept_b)).status_code == 403
    assert (await world.upload(admin, department=None)).status_code == 403

    listed = (await admin.get(DOCUMENTS, page_size=100)).json()["data"]
    ids = {item["id"] for item in listed}
    assert own["id"] in ids and company["id"] not in ids and doc_b["id"] not in ids
    assert all(
        item["department_id"] in {str(world.dept_a.id), str(world.dept_a1.id)} for item in listed
    )

    for other in (doc_b["id"], company["id"]):
        path = f"{DOCUMENTS}/{other}"
        assert (await admin.get(path)).status_code == 404
        assert (await admin.patch(path, {"status": "disabled"})).status_code == 404
        assert (await admin.delete(path)).status_code == 404
        assert (await admin.post(f"{path}/reprocess", {})).status_code == 404

    own_path = f"{DOCUMENTS}/{own['id']}"
    assert (await admin.patch(own_path, {"department_id": str(world.dept_b.id)})).status_code == 403
    assert (await admin.patch(own_path, {"department_id": None})).status_code == 403
    moved = await admin.patch(own_path, {"department_id": str(world.dept_a.id), "title": "改名"})
    assert moved.status_code == 200 and moved.json()["data"]["title"] == "改名"
    assert "knowledge_document.department_changed" in await _audit_actions(world, own["id"])

    options = (await admin.get(f"{KNOWLEDGE}/options")).json()["data"]
    assert options["allow_company_wide"] is False
    assert {d["id"] for d in options["departments"]} == {
        str(world.dept_a.id),
        str(world.dept_a1.id),
    }
    stats = (await admin.get(f"{KNOWLEDGE}/stats")).json()["data"]
    assert stats["total_documents"] == len(listed)


async def _audit_actions(world: KnowledgeWorld, document_id: str) -> set[str]:
    engine = create_async_engine(world.database_url)
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(
                select(AuditLog.action).where(
                    AuditLog.resource_type == "knowledge_document",
                    AuditLog.resource_id == document_id,
                )
            )
            return {row[0] for row in rows}
    finally:
        await engine.dispose()
