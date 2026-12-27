"""通知寄送（P6-c，#63）：寄送邏輯在平台，n8n 只呼叫 `POST /notifications/send`。

為什麼放平台：SMTP 密碼與 Teams Webhook URL 是外部連線（#61）的憑證，只在平台解密、不落 n8n；
版型、測試環境改寄、寄送紀錄、稽核也都集中在這裡。

- Email：外部連線類型 `smtp`；每位收件人一封信
  （`smtplib` 在 `asyncio.to_thread` 裡跑，一次 send 共用
  一條 SMTP 連線）。收件人沒帶 email 時用平台使用者的 email。
- Teams：外部連線類型 `teams_webhook`（Incoming Webhook 是頻道，**一次 send 只 POST 一次**），
  送 Adaptive Card（沒有 card 時送純文字）。
- 偏好再檢查一次：有 `user_id` 且有 `event_type` 的收件人，該管道被關掉就不寄（skipped）。
- **測試環境改寄**（`NOTIFICATIONS_REDIRECT_TO`／`NOTIFICATIONS_ALLOWLIST`）：
  - 有設改寄信箱：不在白名單的收件人一律改寄到改寄信箱，內容頂部標示原收件人；
  - 只設白名單：不在白名單的收件人不寄（skipped `not_in_allowlist`）；
  - Teams 的目的地是連線本身（頻道），改寄模式下只在卡片頂部標示原收件人。
- SSRF：SMTP 主機與 Webhook 主機都先過外部連線的 `ensure_allowed`
  （擋 loopback、link-local、平台內部服務）。
- 每一封寫 `notification_deliveries`；失敗另寫稽核 `notification.delivery_failed`。
  錯誤訊息不含憑證。
"""

from __future__ import annotations

import asyncio
import contextlib
import smtplib
import ssl
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.message import EmailMessage
from html import escape as html_escape
from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import NotificationSettings
from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import (
    AutomationFlow,
    ExternalConnection,
    ExternalConnectionProject,
    NotificationDelivery,
    User,
)
from app.schemas.common import ErrorCode
from app.schemas.notifications import (
    DeliveryItem,
    RecipientRef,
    RenderedContent,
    SendResult,
)
from app.services.audit import system_entry
from app.services.integration_crypto import CredentialCipher, CredentialDecryptError
from app.services.integration_probe import BlockedTargetError, ConnectionProber, scrub_probe_message
from app.services.notification_preferences import is_enabled, load_preferences
from app.services.notification_render import (
    redirect_notice,
    with_redirect_notice_card,
    with_redirect_notice_html,
)

logger = get_logger(__name__)

DELIVERY_FAILED = "notification.delivery_failed"
AUDIT_RESOURCE = "notification_delivery"
CONNECTION_TYPES = {"email": "smtp", "teams": "teams_webhook"}
_ERROR_MAX = 500


@dataclass(frozen=True)
class AttachmentFile:
    """Email 附件（報表匯出檔，P6-e #66）。"""

    filename: str
    maintype: str
    subtype: str
    content: bytes


@dataclass
class SendInput:
    channel: str
    connection_id: uuid.UUID
    recipients: list[RecipientRef]
    rendered: RenderedContent
    project_id: uuid.UUID | None = None
    event_id: uuid.UUID | None = None
    event_type: str | None = None
    flow_id: uuid.UUID | None = None
    attachments: list[AttachmentFile] = field(default_factory=list)


@dataclass
class _Target:
    user_id: uuid.UUID | None
    to: list[str]
    original: str | None
    notice: str | None


@dataclass
class _Row:
    user_id: uuid.UUID | None
    to_address: str
    original: str | None
    status: str
    error: str | None = None


def _short(text: str) -> str:
    return text if len(text) <= _ERROR_MAX else text[: _ERROR_MAX - 1] + "…"


def _allowed(address: str, entries: frozenset[str]) -> bool:
    lowered = address.lower()
    domain = "@" + lowered.rsplit("@", 1)[-1]
    return lowered in entries or domain in entries


def _smtp_error(exc: BaseException) -> str:
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return "SMTP 登入被拒，請確認連線的帳號與密碼"
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return "收件人被 SMTP 伺服器拒絕"
    if isinstance(exc, smtplib.SMTPSenderRefused):
        return "寄件人被 SMTP 伺服器拒絕"
    if isinstance(exc, ssl.SSLError):
        return "TLS 協商失敗，請確認加密方式與埠號"
    if isinstance(exc, smtplib.SMTPException):
        return "SMTP 通訊失敗"
    if isinstance(exc, TimeoutError):
        return "SMTP 連線逾時"
    if isinstance(exc, OSError):
        return "無法連線到 SMTP 主機"
    return f"寄送失敗（{type(exc).__name__}）"


class NotificationSender:
    def __init__(
        self,
        session: AsyncSession,
        cipher: CredentialCipher,
        prober: ConnectionProber,
        settings: NotificationSettings,
    ) -> None:
        self._session = session
        self._cipher = cipher
        self._prober = prober
        self._settings = settings

    # ---- 連線 ----

    async def _connection(
        self, data: SendInput, *, enforce_project: bool
    ) -> tuple[ExternalConnection, str | None]:
        row = await self._session.get(ExternalConnection, data.connection_id)
        if row is None:
            raise AppError(404, ErrorCode.NOT_FOUND, "找不到這條外部連線")
        expected = CONNECTION_TYPES[data.channel]
        if row.type != expected:
            raise AppError(
                422,
                ErrorCode.INTEGRATION_TYPE_NOT_SUPPORTED,
                f"{data.channel} 通知需要 {expected} 類型的連線（這條是 {row.type}）",
            )
        if enforce_project:
            allowed = await self._session.scalar(
                select(ExternalConnectionProject.project_id).where(
                    ExternalConnectionProject.connection_id == row.id,
                    ExternalConnectionProject.project_id == data.project_id,
                )
            )
            if allowed is None:
                raise AppError(
                    403,
                    ErrorCode.INTEGRATION_PROJECT_NOT_ALLOWED,
                    "這個 Project 不在連線的允許清單內",
                )
        if row.status != "active":
            raise AppError(409, ErrorCode.INTEGRATION_DISABLED, "這條連線已停用")
        try:
            payload = (
                {}
                if row.encrypted_credentials is None
                else self._cipher.decrypt(row.encrypted_credentials, connection_id=row.id)
            )
        except CredentialDecryptError:
            raise AppError(
                503,
                ErrorCode.INTEGRATIONS_KEY_MISMATCH,
                "憑證無法解密：加密金鑰與儲存時不符，請 IT Admin 確認 INTEGRATIONS_ENCRYPTION_KEY",
            ) from None
        return row, payload.get("secret")

    # ---- 收件人 ----

    async def _eligible(
        self, data: SendInput
    ) -> tuple[list[tuple[RecipientRef, User | None]], list[_Row]]:
        user_ids = [ref.user_id for ref in data.recipients if ref.user_id is not None]
        users: dict[uuid.UUID, User] = {}
        if user_ids:
            rows = await self._session.scalars(select(User).where(User.id.in_(user_ids)))
            users = {user.id: user for user in rows.all()}
        preferences = await load_preferences(self._session, user_ids) if data.event_type else {}
        eligible: list[tuple[RecipientRef, User | None]] = []
        skipped: list[_Row] = []
        for ref in data.recipients:
            user = users.get(ref.user_id) if ref.user_id is not None else None
            label = ref.email or (user.email if user else None) or ref.display_name or "（未知）"
            if ref.user_id is not None and (user is None or user.status != "active"):
                skipped.append(_Row(ref.user_id, label, None, "skipped", "使用者不存在或已停用"))
                continue
            if (
                ref.user_id is not None
                and data.event_type
                and not is_enabled(
                    preferences.get(ref.user_id, []),
                    project_id=data.project_id,
                    event_type=data.event_type,
                    channel=data.channel,
                )
            ):
                skipped.append(_Row(ref.user_id, label, None, "skipped", "使用者關閉了這個管道"))
                continue
            eligible.append((ref, user))
        return eligible, skipped

    def _email_targets(
        self, eligible: list[tuple[RecipientRef, User | None]], *, account_email: bool = False
    ) -> tuple[list[_Target], list[_Row]]:
        """`account_email=True`（帶報表附件）：一律用平台帳號的 email，不採用請求帶來的地址。"""
        settings = self._settings
        entries = settings.allowlist_entries
        redirect = settings.redirect_addresses
        targets: list[_Target] = []
        skipped: list[_Row] = []
        for ref, user in eligible:
            requested = None if account_email else ref.email
            address = (requested or (user.email if user else "") or "").strip()
            if not address or "@" not in address:
                skipped.append(
                    _Row(ref.user_id, ref.display_name or "（未知）", None, "skipped", "沒有 email")
                )
                continue
            if not settings.redirect_active or (entries and _allowed(address, entries)):
                targets.append(_Target(ref.user_id, [address], None, None))
            elif redirect:
                targets.append(_Target(ref.user_id, redirect, address, redirect_notice([address])))
            else:
                skipped.append(_Row(ref.user_id, address, None, "skipped", "不在通知白名單"))
        return targets, skipped

    # ---- Email ----

    def _message(
        self,
        from_address: str,
        target: _Target,
        rendered: RenderedContent,
        attachments: list[AttachmentFile] | None = None,
    ) -> EmailMessage:
        message = EmailMessage()
        message["From"] = from_address
        message["To"] = ", ".join(target.to)
        message["Subject"] = rendered.subject or "jb-one 通知"
        text = rendered.text
        html = rendered.html
        if target.notice:
            text = f"{target.notice}\n\n{text}"
            if html:
                html = with_redirect_notice_html(html, target.notice)
        if attachments:
            names = "、".join(attachment.filename for attachment in attachments)
            text = f"{text}\n\n附件：{names}"
            if html:
                note = f'<p style="margin-top:16px">附件：{html_escape(names)}</p>'
                html = (
                    html.replace("</body>", note + "</body>", 1)
                    if "</body>" in html
                    else html + note
                )
        message.set_content(text)
        if html:
            message.add_alternative(html, subtype="html")
        for attachment in attachments or []:
            message.add_attachment(
                attachment.content,
                maintype=attachment.maintype,
                subtype=attachment.subtype,
                filename=attachment.filename,
            )
        return message

    async def _send_email(
        self,
        connection: ExternalConnection,
        secret: str | None,
        targets: list[_Target],
        rendered: RenderedContent,
        attachments: list[AttachmentFile] | None = None,
    ) -> list[_Row]:
        config = connection.config
        host = str(config["host"])
        port = int(config.get("port", 587))
        security = str(config.get("security", "starttls"))
        username = config.get("username")
        from_address = str(config["from_address"])
        timeout = self._settings.notifications_send_timeout_seconds

        def row(target: _Target, status: str, error: str | None = None) -> _Row:
            return _Row(
                target.user_id,
                ", ".join(target.to),
                target.original,
                status,
                None if error is None else _short(scrub_probe_message(error, secret)),
            )

        try:
            await self._prober.ensure_allowed(host, port)
        except BlockedTargetError as exc:
            return [row(target, "failed", str(exc)) for target in targets]
        messages = [
            (target, self._message(from_address, target, rendered, attachments))
            for target in targets
        ]

        def run() -> list[tuple[_Target, str | None]]:
            client = self._prober.smtp_client(security, host, port, timeout)
            outcomes: list[tuple[_Target, str | None]] = []
            try:
                client.ehlo()
                if security == "starttls":
                    client.starttls(context=ssl.create_default_context())
                    client.ehlo()
                if username:
                    client.login(str(username), secret or "")
                for target, message in messages:
                    try:
                        client.send_message(message)  # type: ignore[attr-defined]
                    except smtplib.SMTPException as exc:
                        outcomes.append((target, _smtp_error(exc)))
                    else:
                        outcomes.append((target, None))
                with contextlib.suppress(Exception):
                    client.quit()
            finally:
                with contextlib.suppress(Exception):  # 關閉失敗不影響結果
                    client.close()
            return outcomes

        try:
            outcomes = await asyncio.wait_for(asyncio.to_thread(run), timeout * 2 + 5)
        except Exception as exc:  # 連線層失敗：這一批都算失敗
            message = _smtp_error(exc)
            return [row(target, "failed", message) for target in targets]
        return [
            row(target, "sent" if error is None else "failed", error) for target, error in outcomes
        ]

    # ---- Teams ----

    async def _send_teams(
        self,
        connection: ExternalConnection,
        secret: str | None,
        eligible: list[tuple[RecipientRef, User | None]],
        rendered: RenderedContent,
    ) -> list[_Row]:
        label = "teams:" + str(connection.config.get("channel_label") or connection.name)
        url = secret or ""
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname:
            return [_Row(None, label, None, "failed", "Webhook URL 必須是 https:// 開頭的網址")]
        try:
            await self._prober.ensure_allowed(parts.hostname, parts.port or 443)
        except BlockedTargetError as exc:
            return [_Row(None, label, None, "failed", str(exc))]
        card = rendered.card
        text = rendered.text
        if self._settings.redirect_active:
            names = [
                ref.email or (user.email if user else None) or ref.display_name or "（未知）"
                for ref, user in eligible
            ]
            notice = redirect_notice(names)
            text = f"{notice}\n\n{text}"
            if card:
                card = with_redirect_notice_card(card, notice)
        body: dict[str, Any] = (
            {
                "type": "message",
                "attachments": [
                    {
                        "contentType": "application/vnd.microsoft.card.adaptive",
                        "contentUrl": None,
                        "content": card,
                    }
                ],
            }
            if card
            else {"text": text}
        )
        try:
            async with httpx.AsyncClient(
                transport=self._prober.http_transport,
                timeout=self._settings.notifications_send_timeout_seconds,
                follow_redirects=False,
            ) as client:
                response = await client.post(url, json=body)
        except httpx.TimeoutException:
            return [_Row(None, label, None, "failed", "Teams Webhook 逾時")]
        except httpx.HTTPError:
            return [_Row(None, label, None, "failed", "無法連線到 Teams Webhook")]
        if 200 <= response.status_code < 300:
            return [_Row(None, label, None, "sent")]
        return [
            _Row(None, label, None, "failed", f"Teams Webhook 回應 HTTP {response.status_code}")
        ]

    # ---- 入口 ----

    async def send(self, data: SendInput, *, enforce_project: bool = True) -> SendResult:
        connection, secret = await self._connection(data, enforce_project=enforce_project)
        if (
            data.flow_id is not None
            and await self._session.get(AutomationFlow, data.flow_id) is None
        ):
            data.flow_id = None  # 流程已刪除（或 ID 錯）：紀錄照寫，只是不關聯
        eligible, rows = await self._eligible(data)
        if data.channel == "email":
            targets, skipped = self._email_targets(eligible, account_email=bool(data.attachments))
            rows.extend(skipped)
            if targets:
                rows.extend(
                    await self._send_email(
                        connection, secret, targets, data.rendered, data.attachments
                    )
                )
        elif eligible:
            rows.extend(await self._send_teams(connection, secret, eligible, data.rendered))
        return await self._record(data, connection, rows)

    async def _record(
        self, data: SendInput, connection: ExternalConnection, rows: list[_Row]
    ) -> SendResult:
        now = datetime.now(UTC)
        items: list[DeliveryItem] = []
        for row in rows:
            delivery = NotificationDelivery(
                id=uuid.uuid4(),
                channel=data.channel,
                connection_id=connection.id,
                recipient_user_id=row.user_id,
                to_address=row.to_address[:320],
                original_address=None if row.original is None else row.original[:320],
                event_id=data.event_id,
                flow_id=data.flow_id,
                project_id=data.project_id,
                status=row.status,
                error=row.error,
                sent_at=now if row.status == "sent" else None,
            )
            self._session.add(delivery)
            if row.status == "failed":
                self._session.add(
                    system_entry(
                        DELIVERY_FAILED,
                        AUDIT_RESOURCE,
                        delivery.id,
                        {
                            "channel": data.channel,
                            "connection_id": connection.id,
                            "to_address": delivery.to_address,
                            "recipient_user_id": row.user_id,
                            "event_id": data.event_id,
                            "flow_id": data.flow_id,
                            "project_id": data.project_id,
                            "error": row.error,
                        },
                    )
                )
                logger.warning(
                    "notification_delivery_failed",
                    channel=data.channel,
                    connection_id=str(connection.id),
                    error=row.error,
                )
            items.append(
                DeliveryItem(
                    id=delivery.id,
                    recipient_user_id=row.user_id,
                    to_address=delivery.to_address,
                    original_address=delivery.original_address,
                    status=row.status,
                    error=row.error,
                )
            )
        await self._session.commit()
        return SendResult(
            deliveries=items,
            sent=sum(1 for item in items if item.status == "sent"),
            failed=sum(1 for item in items if item.status == "failed"),
            skipped=sum(1 for item in items if item.status == "skipped"),
        )
