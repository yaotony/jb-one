"""對話、訊息、附件 API（#26）。

可見性沿用 Project（ADR-0010）、分頁、附件類型與大小、抽文字、下載權限。

身分（沿用 Phase 1 的 fixture 寫法）：
- member：專案成員（General User）→ 讀寫 200
- outsider：同部門但不是成員 → 404
- admin：System Admin（不是成員）→ 讀寫 200
- auditor：讀 200、寫 403
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.permissions import AUDITOR, DEPARTMENT_ADMIN, GENERAL_USER, SYSTEM_ADMIN
from app.models import Attachment
from tests.attachment_samples import docx_bytes, pdf_bytes, png_bytes, xlsx_bytes
from tests.auth_helpers import audit_rows
from tests.conftest import ClientFactory
from tests.project_helpers import (
    PROJECTS,
    Actor,
    add_member,
    create_department,
    create_user_in,
    make_project,
    sign_in,
)

pytestmark = pytest.mark.integration

CONVERSATIONS = "/api/v1/conversations"
ATTACHMENTS = "/api/v1/attachments"


@dataclass
class World:
    database_url: str
    attachment_root: Path
    owner: Actor
    member: Actor
    outsider: Actor
    dept_admin: Actor
    admin: Actor
    auditor: Actor
    project: dict[str, Any]

    @property
    def project_id(self) -> str:
        return str(self.project["id"])

    @property
    def conversations_path(self) -> str:
        return f"{PROJECTS}/{self.project_id}/conversations"

    @property
    def attachments_path(self) -> str:
        return f"{PROJECTS}/{self.project_id}/attachments"


@pytest.fixture
async def world(
    migrated_database: str, make_auth_client: ClientFactory, tmp_path: Path
) -> AsyncIterator[World]:
    db = migrated_database
    root = await create_department(db)
    async with make_auth_client(attachment_root=str(tmp_path)) as client:
        owner = await sign_in(client, await create_user_in(db, root, GENERAL_USER))
        member = await sign_in(client, await create_user_in(db, root, GENERAL_USER))
        outsider = await sign_in(client, await create_user_in(db, root, GENERAL_USER))
        dept_admin = await sign_in(client, await create_user_in(db, root, DEPARTMENT_ADMIN))
        admin = await sign_in(client, await create_user_in(db, root, SYSTEM_ADMIN))
        auditor = await sign_in(client, await create_user_in(db, root, AUDITOR))
        project = await make_project(owner, "對話測試專案")
        assert (await add_member(owner, str(project["id"]), member.account)).status_code == 201
        yield World(db, tmp_path, owner, member, outsider, dept_admin, admin, auditor, project)


async def upload(
    actor: Actor,
    path: str,
    filename: str,
    content: bytes,
    mime: str,
    **form: str,
) -> httpx.Response:
    return await actor.client.post(
        path, headers=actor.headers, files={"file": (filename, content, mime)}, data=form or None
    )


async def new_conversation(actor: Actor, world: World, title: str = "請假需求") -> dict[str, Any]:
    response = await actor.post(world.conversations_path, {"title": title})
    assert response.status_code == 201, response.text
    data: dict[str, Any] = response.json()["data"]
    return data


# ---- 權限矩陣 ----


async def test_permission_matrix_for_conversations_and_messages(world: World) -> None:
    conversation = await new_conversation(world.member, world)
    messages_path = f"{CONVERSATIONS}/{conversation['id']}/messages"

    for reader in (world.member, world.owner, world.admin, world.dept_admin, world.auditor):
        listed = await reader.get(world.conversations_path)
        assert listed.status_code == 200, listed.text
        assert conversation["id"] in {c["id"] for c in listed.json()["data"]}
        assert (await reader.get(messages_path)).status_code == 200

    # 看不到專案：一律 404，不洩漏是否存在
    assert (await world.outsider.get(world.conversations_path)).status_code == 404
    assert (await world.outsider.get(messages_path)).status_code == 404
    assert (await world.outsider.post(messages_path, {"content": "hi"})).status_code == 404
    assert (
        await world.outsider.patch(f"{CONVERSATIONS}/{conversation['id']}", {"title": "x"})
    ).status_code == 404

    # Auditor 寫入 403
    assert (await world.auditor.post(world.conversations_path, {"title": "x"})).status_code == 403
    assert (await world.auditor.post(messages_path, {"content": "hi"})).status_code == 403
    assert (
        await world.auditor.patch(f"{CONVERSATIONS}/{conversation['id']}", {"title": "x"})
    ).status_code == 403
    auditor_upload = await upload(
        world.auditor, world.attachments_path, "a.txt", b"x", "text/plain"
    )
    assert auditor_upload.status_code == 403

    # 管理者（非成員）可以寫
    for writer in (world.admin, world.dept_admin):
        assert (await writer.post(messages_path, {"content": "管理者補充"})).status_code == 201


async def test_create_conversation_is_audited_and_listed(world: World) -> None:
    conversation = await new_conversation(world.member, world, "  請假系統需求  ")
    assert conversation["title"] == "請假系統需求"
    assert conversation["status"] == "open"
    assert conversation["message_count"] == 0
    assert conversation["last_message_at"] is None
    assert conversation["created_by"]["id"] == str(world.member.id)

    rows = await audit_rows(
        world.database_url, user_id=world.member.id, action="conversation.create"
    )
    assert rows and rows[-1].resource_id == conversation["id"]
    assert rows[-1].details["project_id"] == world.project_id


async def test_messages_order_pagination_and_fields(world: World) -> None:
    conversation = await new_conversation(world.member, world)
    path = f"{CONVERSATIONS}/{conversation['id']}/messages"
    for index in range(5):
        actor = world.member if index % 2 == 0 else world.owner
        response = await actor.post(path, {"content": f"第 {index} 則"})
        assert response.status_code == 201, response.text
    created = response.json()["data"]
    assert created["role"] == "user"
    assert created["agent_code"] is None
    assert created["task_id"] is None
    assert created["attachments"] == []
    assert created["author"]["id"] == str(world.member.id)

    first = await world.owner.get(path, page=1, page_size=2)
    body = first.json()
    assert body["meta"] == {"page": 1, "page_size": 2, "total": 5}
    assert [m["content"] for m in body["data"]] == ["第 0 則", "第 1 則"]
    assert [m["is_mine"] for m in body["data"]] == [False, True]

    last = await world.owner.get(path, page=3, page_size=2)
    assert [m["content"] for m in last.json()["data"]] == ["第 4 則"]

    listed = await world.member.get(world.conversations_path)
    item = next(c for c in listed.json()["data"] if c["id"] == conversation["id"])
    assert item["message_count"] == 5
    assert item["last_message_at"] is not None


async def test_message_validation(world: World) -> None:
    conversation = await new_conversation(world.member, world)
    path = f"{CONVERSATIONS}/{conversation['id']}/messages"
    assert (await world.member.post(path, {"content": "   "})).status_code == 422
    assert (await world.member.post(path, {"content": "x" * 20001})).status_code == 422


async def test_rename_and_archive_conversation(world: World) -> None:
    conversation = await new_conversation(world.member, world)
    detail = f"{CONVERSATIONS}/{conversation['id']}"

    renamed = await world.member.patch(detail, {"title": "新名稱"})
    assert renamed.status_code == 200
    assert renamed.json()["data"]["title"] == "新名稱"

    archived = await world.member.patch(detail, {"status": "archived"})
    assert archived.json()["data"]["status"] == "archived"
    # 預設列表不含已封存；include_archived 才看得到
    assert conversation["id"] not in {
        c["id"] for c in (await world.member.get(world.conversations_path)).json()["data"]
    }
    assert conversation["id"] in {
        c["id"]
        for c in (await world.member.get(world.conversations_path, include_archived="true")).json()[
            "data"
        ]
    }
    blocked = await world.member.post(f"{detail}/messages", {"content": "還能說話嗎"})
    assert blocked.status_code == 409

    assert (await world.member.patch(detail, {"status": "completed"})).status_code == 422
    reopened = await world.member.patch(detail, {"status": "open"})
    assert reopened.json()["data"]["status"] == "open"


async def test_archived_project_is_read_only(world: World) -> None:
    conversation = await new_conversation(world.member, world)
    assert (await world.owner.delete(f"{PROJECTS}/{world.project_id}")).status_code == 200
    assert (await world.member.get(world.conversations_path)).status_code == 200
    assert (await world.member.post(world.conversations_path, {"title": "x"})).status_code == 409
    path = f"{CONVERSATIONS}/{conversation['id']}/messages"
    assert (await world.member.post(path, {"content": "x"})).status_code == 409


# ---- 附件 ----


async def _stored_attachment(database_url: str, attachment_id: str) -> Attachment:
    engine = create_async_engine(database_url)
    try:
        async with AsyncSession(engine) as session:
            row = await session.scalar(select(Attachment).where(Attachment.id == attachment_id))
    finally:
        await engine.dispose()
    assert row is not None
    return row


async def test_upload_pdf_extracts_text_and_attaches_to_message(world: World) -> None:
    conversation = await new_conversation(world.member, world)
    uploaded = await upload(
        world.member,
        world.attachments_path,
        "需求說明.pdf",
        pdf_bytes("Annual leave needs three days notice"),
        "application/pdf",
        conversation_id=conversation["id"],
    )
    assert uploaded.status_code == 201, uploaded.text
    attachment = uploaded.json()["data"]
    assert attachment["mime"] == "application/pdf"
    assert attachment["has_text"] is True
    assert "Annual leave needs three days notice" in attachment["excerpt"]
    assert attachment["has_thumbnail"] is False

    stored = await _stored_attachment(world.database_url, attachment["id"])
    assert "three days notice" in (stored.extracted_text or "")
    # 存放路徑用 uuid 分層，不含原檔名
    assert "需求說明" not in stored.storage_path
    assert (world.attachment_root / stored.storage_path).is_file()

    path = f"{CONVERSATIONS}/{conversation['id']}/messages"
    sent = await world.member.post(
        path, {"content": "請看附件", "attachment_ids": [attachment["id"]]}
    )
    assert sent.status_code == 201, sent.text
    message = sent.json()["data"]
    assert [a["id"] for a in message["attachments"]] == [attachment["id"]]
    assert message["attachments"][0]["message_id"] == message["id"]

    # 同一個附件不能掛第二次
    again = await world.member.post(
        path, {"content": "再一次", "attachment_ids": [attachment["id"]]}
    )
    assert again.status_code == 422

    listed = await world.auditor.get(path)
    assert listed.json()["data"][0]["attachments"][0]["filename"] == "需求說明.pdf"

    rows = await audit_rows(world.database_url, user_id=world.member.id, action="attachment.upload")
    assert rows and rows[-1].resource_id == attachment["id"]
    assert rows[-1].details["mime"] == "application/pdf"


async def test_upload_docx_and_xlsx_extract_text(world: World) -> None:
    docx = await upload(world.member, world.attachments_path, "規則.docx", docx_bytes(), "")
    assert docx.status_code == 201, docx.text
    assert "特休需提前三天申請" in docx.json()["data"]["excerpt"]

    xlsx = await upload(
        world.member,
        world.attachments_path,
        "名單.xlsx",
        xlsx_bytes(),
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    assert xlsx.status_code == 201, xlsx.text
    assert "E000\t員工0\t人資部" in xlsx.json()["data"]["excerpt"]


async def test_upload_image_has_thumbnail_and_no_text(world: World) -> None:
    uploaded = await upload(
        world.member, world.attachments_path, "畫面.png", png_bytes(), "image/png"
    )
    assert uploaded.status_code == 201, uploaded.text
    data = uploaded.json()["data"]
    assert data["has_text"] is False
    assert data["excerpt"] is None
    assert data["has_thumbnail"] is True

    thumbnail = await world.member.get(f"{ATTACHMENTS}/{data['id']}/thumbnail")
    assert thumbnail.status_code == 200
    assert thumbnail.headers["content-type"] == "image/jpeg"
    assert (await world.outsider.get(f"{ATTACHMENTS}/{data['id']}/thumbnail")).status_code == 404


async def test_upload_rejects_disallowed_type_and_mismatched_content(world: World) -> None:
    exe = await upload(
        world.member, world.attachments_path, "tool.exe", b"MZ\x90", "application/x-msdownload"
    )
    assert exe.status_code == 422
    assert exe.json()["error"]["code"] == "VALIDATION_ERROR"

    html = await upload(world.member, world.attachments_path, "page.html", b"<html>", "text/html")
    assert html.status_code == 422

    fake_pdf = await upload(
        world.member, world.attachments_path, "fake.pdf", b"MZ not pdf", "application/pdf"
    )
    assert fake_pdf.status_code == 422
    # 被拒絕的檔案不留在磁碟上
    assert not [p for p in world.attachment_root.rglob("*") if p.is_file()]


async def test_upload_size_limit(
    world: World, make_auth_client: ClientFactory, tmp_path: Path
) -> None:
    # 預設 20 MB：Content-Length 超過就先擋下
    too_big = await upload(
        world.member, world.attachments_path, "big.txt", b"a" * (20 * 1024 * 1024 + 1), "text/plain"
    )
    assert too_big.status_code == 422
    assert "20 MB" in too_big.json()["error"]["message"]

    # 上限調小時，邊讀邊算也會擋下（不靠 Content-Length）
    async with make_auth_client(
        attachment_root=str(tmp_path / "small"), attachment_max_bytes=1000
    ) as client:
        member = await sign_in(client, world.member.account)
        response = await upload(member, world.attachments_path, "a.txt", b"a" * 2000, "text/plain")
        assert response.status_code == 422
        ok = await upload(member, world.attachments_path, "b.txt", b"a" * 999, "text/plain")
        assert ok.status_code == 201


async def test_download_requires_visibility_and_keeps_filename(world: World) -> None:
    content = "員工,部門\n小明,人資\n".encode()
    uploaded = await upload(
        world.member, world.attachments_path, "名單 2026.csv", content, "text/csv"
    )
    assert uploaded.status_code == 201, uploaded.text
    url = f"{ATTACHMENTS}/{uploaded.json()['data']['id']}"

    for reader in (world.member, world.admin, world.auditor):
        response = await reader.get(url)
        assert response.status_code == 200
        assert response.content == content
        disposition = response.headers["content-disposition"]
        assert disposition.startswith("attachment;")
        assert "filename*=utf-8''" in disposition
        assert response.headers["x-content-type-options"] == "nosniff"

    assert (await world.outsider.get(url)).status_code == 404
    assert (await world.member.client.get(url)).status_code == 401


async def test_attachment_from_other_project_cannot_be_attached(world: World) -> None:
    other_project = await make_project(world.outsider, "別人的專案")
    other = await upload(
        world.outsider,
        f"{PROJECTS}/{other_project['id']}/attachments",
        "x.txt",
        b"secret",
        "text/plain",
    )
    assert other.status_code == 201
    conversation = await new_conversation(world.member, world)
    response = await world.member.post(
        f"{CONVERSATIONS}/{conversation['id']}/messages",
        {"content": "偷掛", "attachment_ids": [other.json()["data"]["id"]]},
    )
    assert response.status_code == 422
    # 下載別的專案的附件：看不到 → 404
    assert (
        await world.member.get(f"{ATTACHMENTS}/{other.json()['data']['id']}")
    ).status_code == 404
