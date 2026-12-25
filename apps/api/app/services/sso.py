"""Entra ID SSO 登入與綁定（ADR-0013）。

流程：
1. `start`：產生 state、nonce、PKCE code_verifier 與瀏覽器綁定值，存 Redis（短 TTL），
   回傳 provider 授權網址。瀏覽器綁定值放在 httpOnly cookie，callback 時比對，
   避免別人把自己的 callback 網址丟給受害者完成登入（login CSRF）。
2. `complete`：一次性取出 state（GETDEL，重放即失效）→ 用 code＋verifier 換 token →
   驗 ID Token → 依 ADR-0013 找帳號：
   - `external_subject`（`<tid>:<oid>`）已存在 → 該帳號登入，不看 email。
   - 不存在 → 以 email（不分大小寫）找帳號；`external_subject` 為空且帳號啟用 → 綁定並登入。
   - 找不到、停用、已綁其他 oid → 拒絕。
   成功時發出與帳密登入相同的 token（`AuthService.issue_login`）。

所有拒絕都寫稽核 `auth.sso.failed`（details.reason 是實際原因），回給前端的只有統一錯誤代碼。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError
from app.core.redis import RedisManager
from app.models import User
from app.services.audit import AuditRecorder
from app.services.auth import ACTIVE_STATUS, USER_RESOURCE, AuthService, ClientInfo, IssuedTokens
from app.services.oidc import IdTokenClaims, OidcError, OidcProvider
from app.services.rate_limit import RateLimiter

# 回給前端的錯誤代碼（302 到 `/login?error=<code>`）；實際原因只在稽核。
SSO_NOT_LINKED = "SSO_NOT_LINKED"
SSO_REJECTED = "SSO_REJECTED"
SSO_UNAVAILABLE = "SSO_UNAVAILABLE"
SSO_RATE_LIMITED = "RATE_LIMITED"
# 停用時兩個端點回 404 的錯誤代碼
SSO_DISABLED = "SSO_DISABLED"

# 稽核 action 名稱
SSO_LOGIN = "auth.sso.login"
SSO_BIND = "auth.sso.bind"
SSO_FAILED = "auth.sso.failed"
SSO_RATE_LIMITED_ACTION = "auth.sso.rate_limited"

DEFAULT_NEXT = "/"
NEXT_MAX_LENGTH = 512
_PROVIDER_ERROR_MAX_LENGTH = 100


class SsoLoginError(Exception):
    """SSO 失敗：`code` 回給前端，`reason` 已寫進稽核。"""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(reason)
        self.code = code
        self.reason = reason


@dataclass(frozen=True)
class SsoStart:
    authorization_url: str
    browser_binding: str


@dataclass(frozen=True)
class SsoLogin:
    tokens: IssuedTokens
    next_path: str


def safe_next_path(value: str | None) -> str:
    """只接受站內相對路徑（`/` 開頭、不是 `//`、沒有反斜線與控制字元），否則回 `/`。"""
    if not value or len(value) > NEXT_MAX_LENGTH:
        return DEFAULT_NEXT
    if not value.startswith("/") or value.startswith("//"):
        return DEFAULT_NEXT
    if "\\" in value or any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
        return DEFAULT_NEXT
    return value


def pkce_challenge(code_verifier: str) -> str:
    """PKCE S256：BASE64URL(SHA256(verifier))，不含 padding。"""
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class SsoService:
    def __init__(
        self,
        session: AsyncSession,
        settings: Settings,
        redis: RedisManager,
        provider: OidcProvider,
        limiter: RateLimiter,
        audit: AuditRecorder,
        auth: AuthService,
    ) -> None:
        self._session = session
        self._settings = settings
        self._redis = redis
        self._provider = provider
        self._limiter = limiter
        self._audit = audit
        self._auth = auth

    def _state_key(self, state: str) -> str:
        return f"{self._settings.sso_redis_key_prefix}:state:{_digest(state)}"

    async def _reject(
        self,
        code: str,
        reason: str,
        *,
        user: User | None = None,
        details: dict[str, Any] | None = None,
    ) -> SsoLoginError:
        user_id = user.id if user else None
        # 拒絕時不會 commit：先 rollback 釋放 users 的列鎖，否則稽核（獨立 session、
        # audit_logs.user_id 有 FK）會等不到 KEY SHARE 鎖而卡住。
        await self._session.rollback()
        await self._audit.record(
            SSO_FAILED,
            USER_RESOURCE,
            user_id,
            {"reason": reason, **(details or {})},
            user_id=user_id,
        )
        return SsoLoginError(code, reason)

    async def _rate_limit(self, client: ClientInfo, stage: str) -> None:
        if not client.ip:
            return
        try:
            await self._limiter.hit(
                "sso:ip",
                client.ip,
                limit=self._settings.sso_rate_limit_ip_max,
                window_seconds=self._settings.sso_rate_limit_window_seconds,
            )
        except AppError:
            await self._audit.record(
                SSO_RATE_LIMITED_ACTION, USER_RESOURCE, details={"stage": stage}, user_id=None
            )
            raise SsoLoginError(SSO_RATE_LIMITED, "rate_limited") from None

    # ---- 開始登入 ----
    async def start(self, next_path: str | None, client: ClientInfo) -> SsoStart:
        await self._rate_limit(client, "login")
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        code_verifier = secrets.token_urlsafe(64)  # 86 字元，符合 RFC 7636 的 43～128
        binding = secrets.token_urlsafe(32)
        try:
            url = await self._provider.authorization_url(
                state=state, nonce=nonce, code_challenge=pkce_challenge(code_verifier)
            )
        except OidcError as exc:
            raise await self._reject(SSO_UNAVAILABLE, exc.reason) from None
        payload = {
            "nonce": nonce,
            "code_verifier": code_verifier,
            "binding": _digest(binding),
            "next": safe_next_path(next_path),
        }
        await self._redis.set(
            self._state_key(state),
            json.dumps(payload),
            ttl_seconds=self._settings.sso_state_ttl_seconds,
        )
        return SsoStart(authorization_url=url, browser_binding=binding)

    async def _take_state(self, state: str) -> dict[str, Any] | None:
        """一次性取出 state（GETDEL）；不存在、過期或已用過都回 None。"""
        raw = await self._redis.client.getdel(self._state_key(state))
        if raw is None:
            return None
        data = json.loads(str(raw))
        return data if isinstance(data, dict) else None

    # ---- callback ----
    async def complete(
        self,
        *,
        code: str | None,
        state: str | None,
        provider_error: str | None,
        browser_binding: str | None,
        client: ClientInfo,
    ) -> SsoLogin:
        await self._rate_limit(client, "callback")
        if not state:
            raise await self._reject(SSO_REJECTED, "state_missing")
        stored = await self._take_state(state)
        if stored is None:
            raise await self._reject(SSO_REJECTED, "state_invalid")
        if not browser_binding or not hmac.compare_digest(
            _digest(browser_binding), str(stored.get("binding", ""))
        ):
            raise await self._reject(SSO_REJECTED, "state_browser_mismatch")
        if provider_error:
            raise await self._reject(
                SSO_REJECTED,
                "provider_error",
                details={"provider_error": provider_error[:_PROVIDER_ERROR_MAX_LENGTH]},
            )
        if not code:
            raise await self._reject(SSO_REJECTED, "code_missing")

        try:
            id_token = await self._provider.exchange_code(
                code=code, code_verifier=str(stored["code_verifier"])
            )
            claims = await self._provider.verify_id_token(id_token, nonce=str(stored["nonce"]))
        except OidcError as exc:
            raise await self._reject(SSO_REJECTED, exc.reason) from None

        user, bound = await self._resolve_user(claims)
        try:
            tokens = await self._auth.issue_login(user, client)
        except IntegrityError:
            # 同一個 oid 同時在兩個請求綁到不同帳號：unique constraint 擋下（_reject 會 rollback）。
            raise await self._reject(
                SSO_REJECTED, "bind_conflict", details=self._claim_details(claims)
            ) from None

        if bound:
            await self._audit.record(
                SSO_BIND,
                USER_RESOURCE,
                user.id,
                {"external_subject": claims.external_subject, "email": claims.email},
                user_id=user.id,
            )
        await self._audit.record(
            SSO_LOGIN,
            USER_RESOURCE,
            user.id,
            {"external_subject": claims.external_subject, "first_bind": bound},
            user_id=user.id,
        )
        return SsoLogin(tokens=tokens, next_path=safe_next_path(str(stored.get("next", ""))))

    @staticmethod
    def _claim_details(claims: IdTokenClaims) -> dict[str, Any]:
        return {"external_subject": claims.external_subject, "email": claims.email}

    async def _resolve_user(self, claims: IdTokenClaims) -> tuple[User, bool]:
        """回傳（帳號, 這次是否新綁定）；不符合 ADR-0013 時丟 SsoLoginError。"""
        details = self._claim_details(claims)
        user = await self._session.scalar(
            select(User)
            .where(User.external_subject == claims.external_subject)
            .with_for_update(key_share=True)
        )
        if user is not None:
            if user.status != ACTIVE_STATUS:
                raise await self._reject(
                    SSO_REJECTED, "account_inactive", user=user, details=details
                )
            return user, False

        if not claims.email:
            raise await self._reject(SSO_NOT_LINKED, "email_missing", details=details)
        candidates = list(
            (
                await self._session.scalars(
                    select(User)
                    .where(func.lower(User.email) == claims.email)
                    .with_for_update(key_share=True)
                )
            ).all()
        )
        if not candidates:
            raise await self._reject(SSO_NOT_LINKED, "user_not_found", details=details)
        if len(candidates) > 1:
            raise await self._reject(SSO_REJECTED, "email_ambiguous", details=details)
        user = candidates[0]
        if user.status != ACTIVE_STATUS:
            raise await self._reject(SSO_REJECTED, "account_inactive", user=user, details=details)
        if user.external_subject is not None:
            raise await self._reject(
                SSO_REJECTED, "already_bound_to_other", user=user, details=details
            )
        user.external_subject = claims.external_subject
        return user, True
