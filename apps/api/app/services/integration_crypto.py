"""外部連線憑證的加解密（P6-d，#61）。

- AES-256-GCM；nonce 每次 `os.urandom(12)`；AAD 綁定連線 ID，密文搬到別列就解不開。
- 密文格式 `v1.<kid>.<base64url(nonce ‖ ciphertext+tag)>`；`kid` 是金鑰 sha256 前 8 碼，
  換金鑰期間用它挑解密的金鑰（`INTEGRATIONS_ENCRYPTION_KEY_PREVIOUS`）。
- 儲存的明文 payload 是 `{"secret": "..."}`。
- 任何例外訊息都不含密文、明文或金鑰。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import IntegrationsSettings, decode_key_b64
from app.models import ExternalConnection

FORMAT_VERSION = "v1"
_NONCE_BYTES = 12
_KEY_BYTES = 32


class CredentialDecryptError(Exception):
    """密文無法解開（金鑰不符、遭竄改、格式錯誤）。訊息不含密文或金鑰。"""


def parse_key(value: str) -> bytes:
    """base64（標準或 urlsafe）字串 → 32 bytes 金鑰；格式錯誤丟 ValueError（不含值）。"""
    return decode_key_b64(value)


def key_id(key: bytes) -> str:
    return hashlib.sha256(key).hexdigest()[:8]


def credential_aad(connection_id: uuid.UUID) -> bytes:
    return f"jb-one:external_connection:{connection_id}".encode()


def credential_hint(secret: str | None) -> str | None:
    """只顯示末 4 碼；太短的秘密一律只給 `****`。"""
    if not secret:
        return None
    if len(secret) >= 8:
        return "****" + secret[-4:]
    return "****"


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _b64d(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


class CredentialCipher:
    def __init__(self, current: bytes, previous: Sequence[bytes] = ()) -> None:
        for key in (current, *previous):
            if len(key) != _KEY_BYTES:
                raise ValueError("金鑰必須是 32 bytes")
        self._keys: dict[str, AESGCM] = {}
        for key in (*previous, current):  # current 最後放，kid 相同時以 current 為準
            self._keys[key_id(key)] = AESGCM(key)
        self.current_kid = key_id(current)
        self._current = self._keys[self.current_kid]

    def encrypt(self, payload: dict[str, str], *, connection_id: uuid.UUID) -> str:
        nonce = os.urandom(_NONCE_BYTES)
        plaintext = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        sealed = self._current.encrypt(nonce, plaintext, credential_aad(connection_id))
        return f"{FORMAT_VERSION}.{self.current_kid}.{_b64e(nonce + sealed)}"

    def decrypt(self, token: str, *, connection_id: uuid.UUID) -> dict[str, str]:
        parts = token.split(".")
        if len(parts) != 3 or parts[0] != FORMAT_VERSION:
            raise CredentialDecryptError("憑證密文格式錯誤")
        aead = self._keys.get(parts[1])
        if aead is None:
            raise CredentialDecryptError("找不到解密用的金鑰（INTEGRATIONS_ENCRYPTION_KEY 不符）")
        try:
            raw = _b64d(parts[2])
            if len(raw) <= _NONCE_BYTES:
                raise ValueError
            plaintext = aead.decrypt(
                raw[:_NONCE_BYTES], raw[_NONCE_BYTES:], credential_aad(connection_id)
            )
            data = json.loads(plaintext)
        except (InvalidTag, ValueError):
            raise CredentialDecryptError("憑證解密失敗（金鑰不符或密文已損毀）") from None
        if not isinstance(data, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in data.items()
        ):
            raise CredentialDecryptError("憑證內容格式錯誤")
        return {str(k): str(v) for k, v in data.items()}

    def is_current(self, token: str) -> bool:
        parts = token.split(".")
        return len(parts) == 3 and parts[0] == FORMAT_VERSION and parts[1] == self.current_kid


def build_cipher(settings: IntegrationsSettings) -> CredentialCipher | None:
    current = settings.encryption_key_bytes
    if current is None:
        return None
    return CredentialCipher(current, settings.previous_key_bytes)


@dataclass
class RekeyReport:
    total: int = 0
    rekeyed: int = 0
    skipped: int = 0
    failed_ids: list[uuid.UUID] = field(default_factory=list)


async def rekey_connections(
    session_factory: async_sessionmaker[AsyncSession],
    cipher: CredentialCipher,
    *,
    batch_size: int = 100,
    dry_run: bool = False,
) -> RekeyReport:
    """把不是目前金鑰加密的憑證重新加密。每批一個交易；解不開的列記錄後跳過。

    `total`＝有憑證的列數；`skipped`＝已是目前金鑰、不用處理的列數。
    """
    report = RekeyReport()
    async with session_factory() as session:
        report.total = int(
            await session.scalar(
                text(
                    "SELECT count(*) FROM external_connections "
                    "WHERE encrypted_credentials IS NOT NULL"
                )
            )
            or 0
        )
        report.skipped = int(
            await session.scalar(
                text(
                    "SELECT count(*) FROM external_connections "
                    "WHERE encrypted_credentials LIKE :prefix"
                ),
                {"prefix": f"{FORMAT_VERSION}.{cipher.current_kid}.%"},
            )
            or 0
        )
    if dry_run:
        # 只計數：解不開的列也要列出
        async with session_factory() as session:
            result = await session.execute(
                select(ExternalConnection.id, ExternalConnection.encrypted_credentials).where(
                    ExternalConnection.encrypted_credentials.is_not(None)
                )
            )
            for row_id, token in result.all():
                if token is None or cipher.is_current(token):
                    continue
                try:
                    cipher.decrypt(token, connection_id=row_id)
                except CredentialDecryptError:
                    report.failed_ids.append(row_id)
                else:
                    report.rekeyed += 1
        return report

    while True:
        async with session_factory() as session, session.begin():
            query = (
                select(ExternalConnection)
                .where(
                    ExternalConnection.encrypted_credentials.is_not(None),
                    ExternalConnection.encrypted_credentials.not_like(
                        f"{FORMAT_VERSION}.{cipher.current_kid}.%"
                    ),
                )
                .order_by(ExternalConnection.id)
                .limit(batch_size)
                .with_for_update()
            )
            if report.failed_ids:
                query = query.where(ExternalConnection.id.not_in(report.failed_ids))
            rows = list((await session.scalars(query)).all())
            if not rows:
                break
            for row in rows:
                assert row.encrypted_credentials is not None  # noqa: S101 - 查詢條件保證
                try:
                    payload = cipher.decrypt(row.encrypted_credentials, connection_id=row.id)
                except CredentialDecryptError:
                    report.failed_ids.append(row.id)
                    continue
                row.encrypted_credentials = cipher.encrypt(payload, connection_id=row.id)
                report.rekeyed += 1
    return report
