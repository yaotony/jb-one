"""端到端驗收（P6-e #66）：排程寄送報表。

    平台排程（run_due_schedules）──schedule.tick──▶ event_outbox
    event-dispatcher（OutboxDispatcher）──HMAC──▶ 假 n8n
    假 n8n 照示範流程 `integrations/n8n/workflows/jb-one-scheduled-report.json` 的節點參數，
    依序呼叫平台節點會呼叫的內部端點（內部簽章）：
        收件人解析（app_role：應用的 manager 角色，經 runtime 內部介面）
        → 每位收件人：匯出報表（`POST /automation/reports/export`，平台經 runtime 內部介面以收件人
          本人的身分匯出 → 附件暫存在 Redis）
        → 通知渲染 → 寄送（帶附件 ID；平台解密 SMTP 憑證，假 SMTP 收信）

只有 n8n 與 SMTP 是測試替身。每位主管收到的附件只有他自己資料列範圍內的資料
（manager 的範圍是本部門）。
"""

from __future__ import annotations

import io
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from openpyxl import load_workbook
from sqlalchemy import select

from app.core.permissions import IT_ADMIN
from app.models import AuditLog, AutomationFlow
from app.services import events
from app.services.automation_schedule import _tick_one
from tests.application_helpers import assign_role
from tests.conftest import ClientFactory
from tests.integration_helpers import CONNECTIONS, install_prober
from tests.notification_helpers import RENDER, RESOLVE, SEND, SendingSmtpFactory, post_internal
from tests.outbox_helpers import OutboxWorld, outbox_world
from tests.project_helpers import create_user_in, sign_in
from tests.runtime_approval_helpers import ApprovalWorld, approval_world
from tests.runtime_helpers import TEST_INTERNAL_SECRET as RUNTIME_INTERNAL_SECRET
from tests.runtime_helpers import (
    RuntimeDb,
    dispose_runtime_app,
    make_runtime_app,
    runtime_db,
)

pytestmark = pytest.mark.integration

__all__ = ["runtime_db"]

EXPORT = "/api/v1/automation/reports/export"
DEMO_FLOW = (
    Path(__file__).resolve().parents[3]
    / "integrations"
    / "n8n"
    / "workflows"
    / "jb-one-scheduled-report.json"
)


def _node(definition: dict[str, Any], node_type: str) -> dict[str, Any]:
    found: dict[str, Any] = next(n for n in definition["nodes"] if n["type"] == node_type)
    return found["parameters"]  # type: ignore[no-any-return]


@pytest.fixture
async def world(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory
) -> AsyncIterator[ApprovalWorld]:
    async with approval_world(runtime_db, redis_url, make_auth_client) as w:
        xm = await create_user_in(runtime_db.database_url, w.departments["X"])
        await assign_role(runtime_db.database_url, w.app.application, "manager", user_id=xm.id)
        w.users["xm"] = xm
        yield w


class FakeReportFlow:
    """假 n8n：收到 schedule.tick 後照示範流程的節點參數執行。

    示範流程是正式環境（`appEnvironment: production`）；測試只部署了測試環境，所以這裡把環境換成
    test，其餘參數（角色、報表、格式、日期區間）都照 JSON。
    """

    def __init__(
        self,
        client: httpx.AsyncClient,
        outbox: OutboxWorld,
        *,
        app_code: str,
        connection: str,
        project_id: str,
    ) -> None:
        definition = json.loads(DEMO_FLOW.read_text(encoding="utf-8"))
        self.recipients = _node(definition, "n8n-nodes-jb-one.jbOneRecipients")
        self.export = _node(definition, "n8n-nodes-jb-one.jbOneExternalCall")
        self.email = _node(definition, "n8n-nodes-jb-one.jbOneSendEmail")
        self.definition = definition
        self.client = client
        self.outbox = outbox
        self.app_code = app_code
        self.connection = connection
        self.project_id = project_id
        self.exports: list[dict[str, Any]] = []
        self.flow_id: str | None = None

    async def deliver_and_run(self) -> list[str]:
        self.outbox.clock.current = datetime.now(UTC) + timedelta(seconds=5)
        report = await self.outbox.make().dispatch_once()
        assert report.failed == 0 and report.retried == 0
        types: list[str] = []
        for received in self.outbox.n8n.received:
            assert received.signature_ok
            envelope = json.loads(received.body)
            if envelope.get("data", {}).get("flow_id") != self.flow_id:
                continue  # 別的測試的事件
            types.append(envelope["event_type"])
            if envelope["event_type"] == events.SCHEDULE_TICK:
                await self._run(envelope)
        return types

    async def _run(self, envelope: dict[str, Any]) -> None:
        [rule] = self.recipients["rules"]["rule"]
        assert rule["type"] == "app_role"
        resolved = await post_internal(
            self.client,
            RESOLVE,
            {
                "project_id": self.project_id,
                "event": envelope,
                "rules": [
                    {
                        "type": "app_role",
                        "application_code": self.app_code,
                        "role_code": rule["roleCode"],
                        "environment": "test",
                    }
                ],
                "channels": self.recipients["channels"],
            },
        )
        assert resolved.status_code == 200, resolved.text
        for recipient in resolved.json()["data"]["recipients"]:
            exported = await post_internal(
                self.client,
                EXPORT,
                {
                    "project_id": self.project_id,
                    "application_code": self.app_code,
                    "environment": "test",
                    "report": self.export["report"],
                    "format": self.export["format"],
                    "range": self.export["range"],
                    "user_id": recipient["user_id"],
                    "flow_id": envelope["data"]["flow_id"],
                    "event_id": envelope["event_id"],
                },
            )
            assert exported.status_code == 200, exported.text
            data = exported.json()["data"]
            self.exports.append({"user_id": recipient["user_id"], **data})
            if data["skipped"]:
                continue  # 節點不輸出這個 item：不寄
            rendered = await post_internal(
                self.client,
                RENDER,
                {
                    "channel": "email",
                    "event": recipient["payload"],
                    "recipient": {"user_id": recipient["user_id"]},
                },
            )
            assert rendered.status_code == 200, rendered.text
            content = rendered.json()["data"]
            sent = await post_internal(
                self.client,
                SEND,
                {
                    "channel": "email",
                    "connection_id": self.connection,
                    "project_id": self.project_id,
                    "event_id": envelope["event_id"],
                    "event_type": envelope["event_type"],
                    "flow_id": envelope["data"]["flow_id"],
                    "recipients": [
                        {
                            "user_id": recipient["user_id"],
                            "display_name": recipient["display_name"],
                            "email": recipient["email"],
                        }
                    ],
                    "rendered": {k: content[k] for k in ("subject", "html", "text")},
                    "attachments": [data["attachment"]["id"]],
                },
            )
            assert sent.status_code == 200, sent.text
            assert sent.json()["data"]["sent"] == 1


def _attachment(message: EmailMessage) -> tuple[str, bytes]:
    [part] = [p for p in message.walk() if p.get_content_disposition() == "attachment"]
    payload = part.get_payload(decode=True)
    assert isinstance(payload, bytes)
    return str(part.get_filename()), payload


def _departments(xlsx: bytes) -> list[str]:
    sheet = load_workbook(io.BytesIO(xlsx)).active
    assert sheet is not None
    values = [[cell.value for cell in row] for row in sheet.iter_rows()]
    header = next(i for i, row in enumerate(values) if row[:1] == ["建立部門"])
    return [str(row[0]) for row in values[header + 1 :]]


async def _last_month(world: ApprovalWorld, record_id: str) -> None:
    first = datetime.now(ZoneInfo("Asia/Taipei")).date().replace(day=1)
    middle = datetime.combine(first - timedelta(days=14), datetime.min.time(), UTC)
    await world.sql(
        "UPDATE <s>work_request SET created_at = $1 WHERE id = $2", middle, uuid.UUID(record_id)
    )


async def test_scheduled_report_is_sent_to_each_manager_with_their_own_rows(
    world: ApprovalWorld, redis_url: str, make_auth_client: ClientFactory
) -> None:
    project_id = str(world.app.project["id"])
    runtime_app = make_runtime_app(world.db, redis_url)
    smtp = SendingSmtpFactory()

    def configure(app: FastAPI) -> None:
        install_prober(app, smtp_factory=smtp, smtp_ssl_factory=smtp)
        app.state.runtime_transport = httpx.ASGITransport(app=runtime_app)

    # 上個月：P 部門兩張、X 部門一張；這個月的單不在上個月的報表裡
    for who in ("a1", "a1", "ax"):
        await _last_month(world, await world.create(who, estimated_hours="4"))
    await world.create("a1", title="這個月的")

    try:
        async with (
            outbox_world(world.db.database_url) as outbox,
            make_auth_client(
                configure=configure, runtime_internal_secret=RUNTIME_INTERNAL_SECRET
            ) as client,
        ):
            admin = await sign_in(
                client,
                await create_user_in(world.db.database_url, world.departments["IT"], IT_ADMIN),
            )
            created = await admin.post(
                CONNECTIONS,
                {
                    "name": f"smtp-{uuid.uuid4().hex[:8]}",
                    "type": "smtp",
                    "config": {
                        "host": "smtp.example.com",
                        "port": 587,
                        "security": "starttls",
                        "username": "mailer",
                        "from_address": "noreply@example.com",
                    },
                    "secret": "smtp-password-9876",
                    "allowed_project_ids": [project_id],
                    "status": "active",
                },
            )
            assert created.status_code == 201, created.text
            flow_runner = FakeReportFlow(
                client,
                outbox,
                app_code=world.app.code,
                connection=str(created.json()["data"]["id"]),
                project_id=project_id,
            )

            # 一條每月排程的流程（推送到 n8n 的部分由 #62 的測試涵蓋，這裡直接寫成啟用中、已到期）
            meta = flow_runner.definition["meta"]["jbOne"]
            due = datetime.now(UTC) - timedelta(minutes=1)
            async with outbox.factory() as session:
                flow = AutomationFlow(
                    project_id=uuid.UUID(project_id),
                    name="排程寄送報表（e2e）",
                    trigger_event_type=meta["trigger_event_type"],
                    cron=meta["cron"],
                    status="active",
                    active_version=1,
                    next_run_at=due,
                )
                session.add(flow)
                await session.commit()
                flow_id = flow.id
            # 資料庫裡可能有別的測試留下的到期流程：只觸發這一條（run_due_schedules 的同一段程式）
            async with outbox.factory() as session:
                assert await _tick_one(session, flow_id, meta["cron"], due)
                await session.commit()
            flow_runner.flow_id = str(flow_id)

            assert await flow_runner.deliver_and_run() == [events.SCHEDULE_TICK]

            pm, tm, xm = (world.users[k] for k in ("pm", "tm", "xm"))
            # manager 角色三個人都有匯出；每封信一個 Excel 附件，內容只有自己部門
            assert {e["user_id"] for e in flow_runner.exports} == {
                str(pm.id),
                str(tm.id),
                str(xm.id),
            }
            by_address = {m["To"]: m for m in smtp.messages}
            assert set(by_address) == {pm.email, tm.email, xm.email}
            names = {}
            for account in (pm, xm, tm):
                filename, content = _attachment(by_address[account.email])
                assert filename.startswith("各部門需求統計_") and filename.endswith(".xlsx")
                names[account.email] = _departments(content)
            assert len(names[pm.email]) == 1 and len(names[xm.email]) == 1
            assert names[pm.email] != names[xm.email]
            assert names[tm.email] == []  # T 部門上個月沒有單
            body = by_address[pm.email].get_body(preferencelist=("plain",))
            assert body is not None and "附件：各部門需求統計_" in body.get_content()
            # 申請人（沒有 manager 角色）沒有收到
            assert world.users["a1"].email not in by_address

            async with outbox.factory() as session:
                audits = (
                    await session.scalars(
                        select(AuditLog).where(
                            AuditLog.action == "report.exported",
                            AuditLog.resource_id == str(world.app.application["id"]),
                        )
                    )
                ).all()
            assert len(audits) == 3
            assert {a.details["viewer_user_id"] for a in audits} == {
                str(pm.id),
                str(tm.id),
                str(xm.id),
            }
            assert all(a.details["flow_id"] == str(flow_id) for a in audits)
    finally:
        await dispose_runtime_app(runtime_app)


async def test_attachment_rules(
    world: ApprovalWorld, redis_url: str, make_auth_client: ClientFactory
) -> None:
    project_id = str(world.app.project["id"])
    runtime_app = make_runtime_app(world.db, redis_url)

    def configure(app: FastAPI) -> None:
        app.state.runtime_transport = httpx.ASGITransport(app=runtime_app)

    def export_body(who: str, **extra: Any) -> dict[str, Any]:
        return {
            "project_id": project_id,
            "application_code": world.app.code,
            "environment": "test",
            "report": "requests_by_department",
            "format": "pdf",
            "user_id": str(world.users[who].id),
            **extra,
        }

    def send_body(who: str, attachments: list[str], channel: str = "email") -> dict[str, Any]:
        return {
            "channel": channel,
            "connection_id": str(uuid.uuid4()),
            "project_id": project_id,
            "recipients": [{"user_id": str(world.users[who].id), "email": "other@example.com"}],
            "rendered": {"subject": "s", "text": "t"},
            "attachments": attachments,
        }

    try:
        async with make_auth_client(
            configure=configure, runtime_internal_secret=RUNTIME_INTERNAL_SECRET
        ) as client:
            pm_export = await post_internal(client, EXPORT, export_body("pm"))
            assert pm_export.status_code == 200, pm_export.text
            data = pm_export.json()["data"]
            assert data["skipped"] is False
            assert data["attachment"]["content_type"] == "application/pdf"
            attachment = data["attachment"]["id"]

            # 申請人看不到這份報表：skipped，不產生附件
            denied = await post_internal(client, EXPORT, export_body("a1"))
            assert denied.json()["data"] == {
                "skipped": True,
                "reason": "no_access",
                "attachment": None,
                "rows": None,
                "truncated": None,
            }
            # 應用不屬於這個專案 422；不存在的報表 404；參數錯誤沿用 runtime 的 422
            other_project = await post_internal(
                client, EXPORT, export_body("pm", project_id=str(uuid.uuid4()))
            )
            assert other_project.status_code == 422
            missing = await post_internal(client, EXPORT, export_body("pm", report="nope"))
            assert missing.status_code == 404
            bad_range = await post_internal(client, EXPORT, export_body("pm", range="nope"))
            assert bad_range.status_code == 422
            assert bad_range.json()["error"]["details"][0]["field"] == "range"

            # 附件只能寄給匯出時的檢視者本人（在檢查 SMTP 連線之前擋下）
            stolen = await post_internal(client, SEND, send_body("xm", [attachment]))
            assert stolen.status_code == 403
            teams = await post_internal(client, SEND, send_body("pm", [attachment], "teams"))
            assert teams.status_code == 422
            expired = await post_internal(client, SEND, send_body("pm", ["x" * 32]))
            assert expired.status_code == 404

            # 收件人解析的 app_role：應用不屬於這個專案 422
            bad_rule = await post_internal(
                client,
                RESOLVE,
                {
                    "project_id": str(uuid.uuid4()),
                    "event": {"event_id": str(uuid.uuid4()), "event_type": "schedule.tick"},
                    "rules": [
                        {
                            "type": "app_role",
                            "application_code": world.app.code,
                            "role_code": "manager",
                            "environment": "test",
                        }
                    ],
                },
            )
            assert bad_rule.status_code in (404, 422)
    finally:
        await dispose_runtime_app(runtime_app)
