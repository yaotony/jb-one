"""驗證 api 簽發的 access token（只驗證，不簽發）。

規則與 api 的 `app.core.security.decode_access_token` 相同：簽章、`exp`／`iat`／`sub`／`iss` 必填、
`iss` 相符、`type == "access"`。runtime 只取出使用者 id，使用者是否存在、啟用中與應用角色一律
重新查資料庫（`identity.resolve_app_roles`），不信任 token 裡的 `roles`。
"""

from __future__ import annotations

import uuid

import jwt

ACCESS_TOKEN_TYPE = "access"  # noqa: S105 - token 種類名稱，不是密碼


class InvalidAccessTokenError(Exception):
    """access token 無效、過期或格式錯誤。"""


def decode_access_token(token: str, *, secret: str, algorithm: str, issuer: str) -> uuid.UUID:
    try:
        payload = jwt.decode(
            token,
            secret,
            algorithms=[algorithm],
            issuer=issuer,
            options={"require": ["exp", "iat", "sub", "iss"]},
        )
        if payload.get("type") != ACCESS_TOKEN_TYPE:
            raise InvalidAccessTokenError("token 種類錯誤")
        return uuid.UUID(str(payload["sub"]))
    except (jwt.PyJWTError, ValueError, KeyError) as exc:
        raise InvalidAccessTokenError(type(exc).__name__) from None
