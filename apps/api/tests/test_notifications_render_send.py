"""通知渲染與寄送（#63）。

Email／Teams 版型、假 SMTP／假 webhook、改寄、白名單、偏好、連線權限、稽核。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest

from tests.conftest import ClientFactory
from tests.notification_helpers import (
    PREFERENCES,
    RENDER,
    SEND,
    TEAMS_URL,
    NotifyWorld,
    message_text,
    notify_world,
    post_internal,
)

pytestmark = pytest.mark.integration


@pytest.fixture
async def world(
    migrated_database: str, make_auth_client: ClientFactory
) -> AsyncIterator[NotifyWorld]:
    async with notify_world(migrated_database, make_auth_client) as built:
        yield built


async def _render(world: NotifyWorld, channel: str, user_id: Any, event: dict[str, Any]) -> Any:
    response = await post_internal(
        world.client,
        RENDER,
        {"channel": channel, "event": event, "recipient": {"user_id": str(user_id)}},
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _rendered(subject: str = "主旨", text: str = "內文") -> dict[str, Any]:
    return {"subject": subject, "html": f"<html><body><p>{text}</p></body></html>", "text": text}


async def _send(world: NotifyWorld, **overrides: Any) -> Any:
    body: dict[str, Any] = {
        "channel": "email",
        "project_id": world.project_id,
        "event_id": str(uuid.uuid4()),
        "event_type": "specification.confirmed",
        "recipients": [
            {"user_id": str(world.owner.id)},
            {"user_id": str(world.member.id), "email": "member.alias@example.com"},
        ],
        "rendered": _rendered(),
    }
    body.update(overrides)
    return await post_internal(world.client, SEND, body)


# ---- 渲染 ----


async def test_render_email_full_and_limited(world: NotifyWorld) -> None:
    event = world.envelope()
    full = await _render(world, "email", world.owner.id, event)
    assert full["channel"] == "email"
    assert world.project["name"] in full["subject"]
    assert "規格文件確認" in full["subject"]
    link = f"/projects/{world.project_id}/workspace"
    for body in (full["html"], full["text"]):
        assert "機密需求規格.md" in body
        assert link in body
    assert "<html" in full["html"]

    # 看不到 Project 的人：即使 n8n 送來完整 payload，渲染時也會再過濾
    limited = await _render(world, "email", world.outsider.id, event)
    assert "機密需求規格" not in limited["html"] + limited["text"]
    assert world.project["name"] in limited["subject"]
    assert f"/projects/{world.project_id}" not in limited["html"]
    assert "沒有這個專案的檢視權限" in limited["text"]


async def test_render_escapes_html(world: NotifyWorld) -> None:
    event = world.envelope()
    event["data"]["specification"]["filename"] = "<script>alert(1)</script>.md"
    rendered = await _render(world, "email", world.owner.id, event)
    assert "<script>" not in rendered["html"]
    assert "&lt;script&gt;" in rendered["html"]


async def test_render_teams_adaptive_card(world: NotifyWorld) -> None:
    rendered = await _render(world, "teams", world.owner.id, world.envelope())
    card = rendered["card"]
    assert card["type"] == "AdaptiveCard"
    facts = next(block for block in card["body"] if block["type"] == "FactSet")["facts"]
    assert {"title": "文件", "value": "機密需求規格.md"} in facts
    [action] = card["actions"]
    assert action["type"] == "Action.OpenUrl"
    assert action["url"].endswith(f"/projects/{world.project_id}/workspace")
    assert rendered["text"]


# ---- 寄送 ----


async def test_send_email_with_fake_smtp(world: NotifyWorld) -> None:
    connection = await world.connection("smtp")
    response = await _send(world, connection_id=connection)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert (data["sent"], data["failed"], data["skipped"]) == (2, 0, 0)

    [smtp] = world.smtp.instances
    assert smtp.calls[:4] == ["ehlo", "starttls", "ehlo", "login"]
    assert smtp.login_args == ("mailer", "smtp-password-9876")
    recipients = [message["To"] for message in smtp.messages]
    assert recipients == [world.owner.account.email, "member.alias@example.com"]
    assert smtp.messages[0]["From"] == "noreply@example.com"
    assert smtp.messages[0]["Subject"] == "主旨"
    assert "內文" in message_text(smtp.messages[0])

    rows = await world.deliveries(connection_id=uuid.UUID(connection))
    assert [(row.status, row.to_address, row.original_address) for row in rows] == [
        ("sent", world.owner.account.email, None),
        ("sent", "member.alias@example.com", None),
    ]
    assert rows[0].recipient_user_id == world.owner.id
    assert rows[0].sent_at is not None
    assert str(rows[0].project_id) == world.project_id


async def test_disabled_channel_is_not_sent(world: NotifyWorld) -> None:
    response = await world.client.put(
        PREFERENCES,
        headers=world.member.headers,
        json={
            "preferences": [{"project_id": world.project_id, "channel": "email", "enabled": False}]
        },
    )
    assert response.status_code == 200, response.text
    connection = await world.connection("smtp")
    data = (await _send(world, connection_id=connection)).json()["data"]
    assert (data["sent"], data["skipped"]) == (1, 1)
    assert [message["To"] for message in world.smtp.messages] == [world.owner.account.email]
    skipped = next(item for item in data["deliveries"] if item["status"] == "skipped")
    assert skipped["recipient_user_id"] == str(world.member.id)


async def test_send_failures_are_recorded_and_audited(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    async with notify_world(
        migrated_database, make_auth_client, smtp_options={"fail_login": True}
    ) as world:
        connection = await world.connection("smtp")
        data = (await _send(world, connection_id=connection)).json()["data"]
        assert (data["sent"], data["failed"]) == (0, 2)
        assert all("登入被拒" in item["error"] for item in data["deliveries"])
        assert "smtp-password-9876" not in json.dumps(data)
        audits = await world.audits("notification.delivery_failed", data["deliveries"][0]["id"])
        assert len(audits) == 1
        assert audits[0].user_id is None
        assert audits[0].details["channel"] == "email"
        assert "smtp-password-9876" not in json.dumps(audits[0].details)


async def test_redirect_replaces_recipients_and_marks_original(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    async with notify_world(
        migrated_database,
        make_auth_client,
        notifications_redirect_to="qa@example.com,qa2@example.com",
    ) as world:
        connection = await world.connection("smtp")
        data = (await _send(world, connection_id=connection)).json()["data"]
        assert data["sent"] == 2
        messages = world.smtp.messages
        assert [message["To"] for message in messages] == [
            "qa@example.com, qa2@example.com",
            "qa@example.com, qa2@example.com",
        ]
        first = message_text(messages[0])
        assert first.startswith("【測試環境改寄】原收件人：" + world.owner.account.email)
        html = next(
            part.get_content()
            for part in messages[0].walk()
            if part.get_content_type() == "text/html"
        )
        assert "【測試環境改寄】" in html
        assert world.owner.account.email.lower() not in [m["To"].lower() for m in messages]
        originals = [item["original_address"] for item in data["deliveries"]]
        assert originals == [world.owner.account.email, "member.alias@example.com"]


async def test_allowlist_keeps_allowed_and_redirects_others(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    async with notify_world(
        migrated_database,
        make_auth_client,
        notifications_allowlist="@example.com",
        notifications_redirect_to="qa@test.local",
    ) as world:
        connection = await world.connection("smtp")
        data = (
            await _send(
                world,
                connection_id=connection,
                recipients=[
                    {"user_id": str(world.owner.id)},  # User.xxx@Example.com → 網域在白名單
                    {"email": "boss@realcorp.tw"},
                ],
            )
        ).json()["data"]
        assert [message["To"] for message in world.smtp.messages] == [
            world.owner.account.email,
            "qa@test.local",
        ]
        assert data["deliveries"][1]["original_address"] == "boss@realcorp.tw"


async def test_allowlist_only_skips_others(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    async with notify_world(
        migrated_database, make_auth_client, notifications_allowlist="ok@realcorp.tw"
    ) as world:
        connection = await world.connection("smtp")
        data = (
            await _send(
                world,
                connection_id=connection,
                recipients=[{"email": "ok@realcorp.tw"}, {"email": "boss@realcorp.tw"}],
            )
        ).json()["data"]
        assert (data["sent"], data["skipped"]) == (1, 1)
        assert [message["To"] for message in world.smtp.messages] == ["ok@realcorp.tw"]


async def test_send_teams_posts_once(world: NotifyWorld) -> None:
    connection = await world.connection("teams_webhook")
    card = {"type": "AdaptiveCard", "version": "1.4", "body": [{"type": "TextBlock", "text": "嗨"}]}
    response = await _send(
        world,
        channel="teams",
        connection_id=connection,
        rendered={"text": "嗨", "card": card},
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert (data["sent"], data["failed"]) == (1, 0)
    [request] = world.teams.requests
    assert str(request.url) == TEAMS_URL
    payload = json.loads(request.content)
    [attachment] = payload["attachments"]
    assert attachment["contentType"] == "application/vnd.microsoft.card.adaptive"
    assert attachment["content"] == card
    assert data["deliveries"][0]["to_address"] == "teams:IT 通知"
    assert TEAMS_URL not in json.dumps(data)


async def test_teams_failure_status(world: NotifyWorld) -> None:
    world.teams_status[0] = 500
    connection = await world.connection("teams_webhook")
    data = (
        await _send(world, channel="teams", connection_id=connection, rendered={"text": "嗨"})
    ).json()["data"]
    assert data["failed"] == 1
    assert "HTTP 500" in data["deliveries"][0]["error"]
    assert json.loads(world.teams.requests[0].content) == {"text": "嗨"}


async def test_send_checks_connection(world: NotifyWorld) -> None:
    not_allowed = await world.connection("smtp", allowed=False)
    response = await _send(world, connection_id=not_allowed)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "INTEGRATION_PROJECT_NOT_ALLOWED"

    teams = await world.connection("teams_webhook")
    wrong_type = await _send(world, connection_id=teams)  # email 用 teams 連線
    assert wrong_type.status_code == 422
    assert wrong_type.json()["error"]["code"] == "INTEGRATION_TYPE_NOT_SUPPORTED"

    disabled = await world.connection("smtp", status="disabled")
    assert (await _send(world, connection_id=disabled)).status_code == 409

    assert (await _send(world, connection_id=str(uuid.uuid4()))).status_code == 404
    assert world.smtp.messages == []


async def test_send_requires_internal_signature(world: NotifyWorld) -> None:
    connection = await world.connection("smtp")
    response = await world.client.post(
        SEND,
        headers=world.admin.headers,
        json={
            "channel": "email",
            "connection_id": connection,
            "project_id": world.project_id,
            "recipients": [{"email": "a@example.com"}],
            "rendered": _rendered(),
        },
    )
    assert response.status_code == 401
    assert world.smtp.messages == []


async def test_blocked_smtp_host_fails(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    async with notify_world(
        migrated_database,
        make_auth_client,
        resolver_mapping={"smtp.example.com": ["127.0.0.1"]},
    ) as world:
        connection = await world.connection("smtp")
        data = (await _send(world, connection_id=connection)).json()["data"]
        assert data["failed"] == 2
        assert world.smtp.instances == []
