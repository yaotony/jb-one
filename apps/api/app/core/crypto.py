"""平台內秘密的加密存放（應用 repo 的 Agent token 等）。

- 演算法：Fernet（AES-128-CBC＋HMAC-SHA256，`cryptography` 套件），密文是 URL-safe base64 字串。
- 金鑰：環境變數 `SECRETS_ENCRYPTION_KEY`（至少 32 字元的隨機字串，
  例如 `openssl rand -base64 48`），以 HKDF-SHA256 推導出 Fernet 金鑰；
  不直接要求 Fernet 格式，免得設定時多一道轉換。
- staging／production 必填；開發與測試沒設定時每次啟動隨機產生
  （重啟後舊密文解不開，要重新產生 token）。
- 換金鑰：目前沒有自動輪替。換了之後既有密文解不開，要先把各應用的 `app_repositories.status`
  改回 `failed`，再呼叫 `POST /applications/{id}/repo/provision` 重新產生 token
  （已是 ready 的應用不會重建；見 docs/SECURITY.md）。
"""

from __future__ import annotations

import base64

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

_HKDF_INFO = b"jb-one platform secrets v1"


class SecretDecryptionError(RuntimeError):
    """密文損壞或金鑰不符（訊息不含密文與金鑰）。"""


def _derive_key(secret: str) -> bytes:
    raw = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=_HKDF_INFO).derive(
        secret.encode("utf-8")
    )
    return base64.urlsafe_b64encode(raw)


class SecretCipher:
    def __init__(self, secret: str) -> None:
        self._fernet = Fernet(_derive_key(secret))

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt(self, ciphertext: str) -> str:
        try:
            return self._fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
        except (InvalidToken, ValueError):
            raise SecretDecryptionError("無法解密：金鑰不符或密文損壞") from None

    def __repr__(self) -> str:
        return "SecretCipher(**********)"
