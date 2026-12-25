"""密碼雜湊（Argon2id）、access token（JWT）、refresh token（不透明字串）。

- 密碼與 token 原文只存在記憶體，資料庫只存雜湊；任何日誌與稽核都不得寫入原文。
- refresh token 是 384 bits 隨機字串，熵夠高，用 SHA-256 雜湊即可（不需要慢雜湊）。
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.core.config import Settings

ACCESS_TOKEN_TYPE = "access"  # noqa: S105 - token 種類名稱，不是密碼

_hasher = PasswordHasher()  # 預設即 Argon2id，參數依 RFC 9106 建議


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def password_needs_rehash(password_hash: str) -> bool:
    try:
        return _hasher.check_needs_rehash(password_hash)
    except InvalidHashError:
        return True


@lru_cache(maxsize=1)
def _dummy_hash() -> str:
    return _hasher.hash(secrets.token_urlsafe(16))


def burn_password_check(password: str) -> None:
    """帳號不存在時也做一次雜湊比對，讓回應時間不透露帳號是否存在。"""
    verify_password(_dummy_hash(), password)


@dataclass(frozen=True)
class AccessToken:
    token: str
    expires_in: int


@dataclass(frozen=True)
class AccessTokenClaims:
    user_id: uuid.UUID
    roles: tuple[str, ...]


class InvalidAccessTokenError(Exception):
    """access token 無效、過期或格式錯誤。"""


def create_access_token(settings: Settings, *, user_id: uuid.UUID, roles: list[str]) -> AccessToken:
    now = datetime.now(UTC)
    ttl = settings.access_token_ttl_seconds
    claims: dict[str, object] = {
        "sub": str(user_id),
        "roles": sorted(roles),
        "type": ACCESS_TOKEN_TYPE,
        "iss": settings.jwt_issuer,
        "iat": now,
        "exp": now + timedelta(seconds=ttl),
        "jti": uuid.uuid4().hex,
    }
    token = jwt.encode(claims, settings.jwt_secret_value, algorithm=settings.jwt_algorithm)
    return AccessToken(token=token, expires_in=ttl)


def decode_access_token(settings: Settings, token: str) -> AccessTokenClaims:
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret_value,
            algorithms=[settings.jwt_algorithm],
            issuer=settings.jwt_issuer,
            options={"require": ["exp", "iat", "sub", "iss"]},
        )
        if payload.get("type") != ACCESS_TOKEN_TYPE:
            raise InvalidAccessTokenError("token 種類錯誤")
        user_id = uuid.UUID(str(payload["sub"]))
        roles = payload.get("roles", [])
        if not isinstance(roles, list):
            raise InvalidAccessTokenError("roles 格式錯誤")
    except (jwt.PyJWTError, ValueError, KeyError) as exc:
        raise InvalidAccessTokenError(type(exc).__name__) from None
    return AccessTokenClaims(user_id=user_id, roles=tuple(str(role) for role in roles))


def generate_refresh_token() -> str:
    return secrets.token_urlsafe(48)


def hash_refresh_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
