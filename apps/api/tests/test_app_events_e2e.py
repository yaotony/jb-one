"""端到端驗收（P6-a2 #68，規格 9 Phase 6）：差旅申請送出 → 主管收到通知 → 逾期提醒 → 核准 →
申請人收到通知。

串起來的元件都是真的平台程式，只有 n8n 與 SMTP 是測試替身：

    runtime（簽核引擎、逾期掃描）──同一個交易──▶ event_outbox
    event-dispatcher（OutboxDispatcher）──HMAC──▶ 假 n8n（驗章、依事件 ID 去重）
    假 n8n 的「流程」＝依序呼叫平台節點會呼叫的內部端點（內部簽章）：
        收件人解析（current_approver 經 runtime 內部介面；applicant 看 payload 的 applicant_id）
        → 通知渲染 → 寄送（平台解密 SMTP 憑證，假 SMTP 收信）

逾期提醒在主管核准之前觸發（要有還在等的關卡才會逾期）。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.core.permissions import IT_ADMIN
from jb_one_runtime.approvals.overdue import scan_overdue
from tests.conftest import ClientFactory
from tests.integration_helpers import CONNECTIONS, install_prober
from tests.notification_helpers import (
    RENDER,
    RESOLVE,
    SEND,
    SendingSmtpFactory,
    message_text,
    post_internal,
)
from tests.outbox_helpers import OutboxWorld, outbox_world
from tests.project_helpers import create_user_in, sign_in
from tests.runtime_approval_helpers import ApprovalWorld, approval_world
from tests.runtime_helpers import (
    TEST_INTERNAL_SECRET as RUNTIME_INTERNAL_SECRET,
)
from tests.runtime_helpers import (
    RuntimeDb,
    dispose_runtime_app,
    make_runtime_app,
    runtime_db,
)

pytestmark = pytest.mark.integration

__all__ = ["runtime_db"]

# 假 n8n 上的三條流程：觸發事件 → 收件人規則
FLOWS: dict[str, list[dict[str, Any]]] = {
    "approval.submitted": [{"type": "current_approver"}],
    "approval.overdue": [{"type": "current_approver"}],
    "approval.completed": [{"type": "applicant"}],
}


def _travel(dsl: dict[str, Any]) -> None:
    """MVP 範例改成差旅申請（實體名稱；送出 → 部門主管核准的流程不變）。"""
    entity = next(e for e in dsl["entities"] if e["code"] == "work_request")
    entity["name"] = "差旅申請"


@pytest.fixture
async def world(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory
) -> AsyncIterator[ApprovalWorld]:
    async with approval_world(runtime_db, redis_url, make_auth_client, dsl_transform=_travel) as w:
        yield w


class FakeFlows:
    """假 n8n 收到事件後執行的流程（呼叫平台節點用的內部端點）。"""

    def __init__(
        self, client: httpx.AsyncClient, outbox: OutboxWorld, connection: str, project_id: str
    ) -> None:
        self.client = client
        self.outbox = outbox
        self.connection = connection
        self.project_id = project_id
        self.handled: set[str] = set()
        self.resolved: list[tuple[str, dict[str, Any]]] = []

    async def deliver_and_run(self) -> list[str]:
        """投遞程序送一輪，再對新收到的事件跑流程；回傳這一輪收到的事件型別。"""
        self.outbox.clock.current = datetime.now(UTC) + timedelta(seconds=5)
        report = await self.outbox.make().dispatch_once()
        assert report.failed == 0 and report.retried == 0
        types: list[str] = []
        for received in self.outbox.n8n.received:
            assert received.signature_ok
            envelope = json.loads(received.body)
            if received.duplicate or envelope["event_id"] in self.handled:
                continue
            self.handled.add(envelope["event_id"])
            types.append(envelope["event_type"])
            rules = FLOWS.get(envelope["event_type"])
            if rules is not None:
                await self._notify(envelope, rules)
        return types

    async def _notify(self, envelope: dict[str, Any], rules: list[dict[str, Any]]) -> None:
        response = await post_internal(
            self.client,
            RESOLVE,
            {
                "project_id": self.project_id,
                "event": envelope,
                "rules": rules,
                "channels": ["email"],
            },
        )
        assert response.status_code == 200, response.text
        resolved = response.json()["data"]
        self.resolved.append((envelope["event_type"], resolved))
        for recipient in resolved["recipients"]:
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
                    "recipients": [
                        {
                            "user_id": recipient["user_id"],
                            "display_name": recipient["display_name"],
                            "email": recipient["email"],
                        }
                    ],
                    "rendered": {
                        "subject": content["subject"],
                        "html": content["html"],
                        "text": content["text"],
                    },
                },
            )
            assert sent.status_code == 200, sent.text
            assert sent.json()["data"]["sent"] == 1


def _mails_to(smtp: SendingSmtpFactory, email: str) -> list[EmailMessage]:
    return [message for message in smtp.messages if message["To"] == email]


async def test_travel_request_notifications_end_to_end(
    world: ApprovalWorld, redis_url: str, make_auth_client: ClientFactory
) -> None:
    a1, pm = world.users["a1"], world.users["pm"]
    project_id = str(world.app.project["id"])
    runtime_app = make_runtime_app(world.db, redis_url)
    smtp = SendingSmtpFactory()

    def configure(app: FastAPI) -> None:
        install_prober(app, smtp_factory=smtp, smtp_ssl_factory=smtp)
        app.state.runtime_transport = httpx.ASGITransport(app=runtime_app)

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
            flows = FakeFlows(client, outbox, str(created.json()["data"]["id"]), project_id)

            # 1. 差旅申請送出 → 主管收到「送出簽核」通知
            record_id = await world.create("a1", title="台中客戶拜訪差旅")
            submitted = await world.transition("a1", record_id, "submit", {"comment": "請核准"})
            assert submitted.status_code == 200, submitted.text
            assert await flows.deliver_and_run() == ["record.created", "approval.submitted"]
            [(_, resolved)] = flows.resolved
            [recipient] = resolved["recipients"]
            assert recipient["user_id"] == str(pm.id)
            # 主管不是 Project 成員，但他是這張單的核准人 → 看得到完整內容
            assert recipient["visibility"] == "full"
            [mail] = _mails_to(smtp, pm.email)
            # 主旨：平台上的應用名稱（測試環境標示出來）＋事件名稱
            app_name = world.app.application["name"]
            assert mail["Subject"] == f"[jb-one] {app_name}（測試環境）｜送出簽核"
            body = message_text(mail)
            assert "台中客戶拜訪差旅" in body and "差旅申請" in body and "主管核准" in body
            assert f"/apps/{world.app.code}/test/request_detail/{record_id}" in body
            assert _mails_to(smtp, a1.email) == []

            # 2. 主管放著不簽 → 逾期提醒（runtime 的逾期掃描）→ 主管再收到一封
            report = await scan_overdue(
                runtime_app.state.runtime_engine,
                runtime_app.state.dsl_cache,
                overdue_hours=24,
                now=datetime.now(UTC) + timedelta(hours=25),
            )
            assert report.events == 1
            assert await flows.deliver_and_run() == ["approval.overdue"]
            reminders = _mails_to(smtp, pm.email)
            assert len(reminders) == 2 and "簽核逾期提醒" in reminders[-1]["Subject"]
            assert "台中客戶拜訪差旅" in message_text(reminders[-1])

            # 3. 主管核准 → 申請人收到「簽核完成」通知（申請人規則看 applicant_id，不是核准的人）
            approved = await world.decide("pm", record_id, "approve", "同意")
            assert approved.status_code == 200, approved.text
            assert await flows.deliver_and_run() == ["approval.approved", "approval.completed"]
            [done] = _mails_to(smtp, a1.email)
            assert "簽核完成" in done["Subject"]
            assert "台中客戶拜訪差旅" in message_text(done)
            assert len(_mails_to(smtp, pm.email)) == 2  # 主管沒有多收

            # 4. 簽完之後「目前簽核人」是空的：再解析一次不會寄給任何人
            last = json.loads(outbox.n8n.received[-1].body)
            again = await post_internal(
                client,
                RESOLVE,
                {"project_id": project_id, "event": last, "rules": [{"type": "current_approver"}]},
            )
            assert again.status_code == 200, again.text
            assert again.json()["data"]["recipients"] == []
            # 不是 Project 成員、也不是這張單關係人的人：只拿到受限版本（沒有單據內容）
            other = await post_internal(
                client,
                RESOLVE,
                {
                    "project_id": project_id,
                    "event": last,
                    "rules": [{"type": "users", "user_ids": [str(world.users["a2"].id)]}],
                },
            )
            [outsider] = other.json()["data"]["recipients"]
            assert outsider["visibility"] == "limited"
            assert "台中客戶拜訪差旅" not in json.dumps(outsider["payload"], ensure_ascii=False)
            limited = await post_internal(
                client,
                RENDER,
                {"channel": "email", "event": last, "recipient": {"user_id": outsider["user_id"]}},
            )
            assert "台中客戶拜訪差旅" not in limited.json()["data"]["text"]

            # 寄送紀錄：三封都成功，各自對應觸發它的事件
            events = {
                json.loads(r.body)["event_id"]: json.loads(r.body)["event_type"]
                for r in outbox.n8n.received
            }
            deliveries = await world.fetch(
                "SELECT to_address, status, event_id FROM notification_deliveries "
                "WHERE project_id = $1 ORDER BY created_at",
                uuid.UUID(project_id),
            )
            assert [
                (d["to_address"], d["status"], events[str(d["event_id"])]) for d in deliveries
            ] == [
                (pm.email, "sent", "approval.submitted"),
                (pm.email, "sent", "approval.overdue"),
                (a1.email, "sent", "approval.completed"),
            ]
    finally:
        await dispose_runtime_app(runtime_app)


async def test_current_approver_reports_runtime_outage(
    world: ApprovalWorld, make_auth_client: ClientFactory
) -> None:
    """runtime 連不上 → 503 RUNTIME_UNAVAILABLE（流程失敗、可重跑，不會寄錯人）。"""

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    def configure(app: FastAPI) -> None:
        app.state.runtime_transport = httpx.MockTransport(refuse)

    project_id = str(world.app.project["id"])
    event = {
        "event_id": str(uuid.uuid4()),
        "event_type": "approval.submitted",
        "project_id": project_id,
        "data": {
            "application": {"code": world.app.code},
            "environment": "test",
            "entity": {"code": "work_request"},
            "record_id": str(uuid.uuid4()),
        },
    }
    async with make_auth_client(
        configure=configure, runtime_internal_secret=RUNTIME_INTERNAL_SECRET
    ) as client:
        response = await post_internal(
            client,
            RESOLVE,
            {"project_id": project_id, "event": event, "rules": [{"type": "current_approver"}]},
        )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "RUNTIME_UNAVAILABLE"
