"""帳密登入、refresh token 輪替、登出、修改密碼。

登入失敗一律回同一個 401（不透露帳號是否存在、是否停用），實際原因寫進稽核。
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError
from app.core.security import (
    burn_password_check,
    create_access_token,
    generate_refresh_token,
    hash_password,
    hash_refresh_token,
    password_needs_rehash,
    verify_password,
)
from app.models import RefreshToken, User
from app.schemas.common import ErrorCode
from app.services.audit import AuditRecorder
from app.services.identity import load_role_codes
from app.services.rate_limit import RateLimiter

ACTIVE_STATUS = "active"
USER_RESOURCE = "user"

# 稽核 action 名稱
LOGIN_SUCCEEDED = "auth.login.succeeded"
LOGIN_FAILED = "auth.login.failed"
LOGIN_RATE_LIMITED = "auth.login.rate_limited"
LOGOUT = "auth.logout"
REFRESH_REUSE_DETECTED = "auth.refresh.reuse_detected"
PASSWORD_CHANGED = "auth.password.changed"  # noqa: S105 - 稽核 action 名稱
PASSWORD_CHANGE_FAILED = "auth.password.change_failed"  # noqa: S105 - 稽核 action 名稱

_INVALID_CREDENTIALS = "帳號或密碼錯誤"
_INVALID_REFRESH = "登入已失效，請重新登入"


@dataclass(frozen=True)
class IssuedTokens:
    access_token: str
    expires_in: int
    refresh_token: str
    refresh_token_id: uuid.UUID
    user_id: uuid.UUID


@dataclass(frozen=True)
class ClientInfo:
    ip: str | None
    user_agent: str | None


def _now() -> datetime:
    return datetime.now(UTC)


def _invalid_refresh() -> AppError:
    return AppError(401, ErrorCode.UNAUTHORIZED, _INVALID_REFRESH)


class AuthService:
    def __init__(
        self,
        session: AsyncSession,
        settings: Settings,
        limiter: RateLimiter,
        audit: AuditRecorder,
    ) -> None:
        self._session = session
        self._settings = settings
        self._limiter = limiter
        self._audit = audit

    # ---- 登入 ----
    async def login(self, identifier: str, password: str, client: ClientInfo) -> IssuedTokens:
        settings = self._settings
        account = identifier.strip().lower()
        try:
            if client.ip:
                await self._limiter.hit(
                    "login:ip",
                    client.ip,
                    limit=settings.login_rate_limit_ip_max,
                    window_seconds=settings.login_rate_limit_window_seconds,
                )
            await self._limiter.check(
                "login:account", account, limit=settings.login_rate_limit_account_max
            )
        except AppError:
            await self._audit.record(
                LOGIN_RATE_LIMITED, USER_RESOURCE, details={"identifier": account}, user_id=None
            )
            raise

        user = await self._session.scalar(
            select(User).where(
                or_(User.employee_no == identifier.strip(), func.lower(User.email) == account)
            )
        )
        reason = await self._check_password(user, password)
        if reason is not None:
            await self._limiter.record(
                "login:account",
                account,
                window_seconds=settings.login_rate_limit_window_seconds,
            )
            await self._audit.record(
                LOGIN_FAILED,
                USER_RESOURCE,
                user.id if user else None,
                {"identifier": account, "reason": reason},
                user_id=user.id if user else None,
            )
            raise AppError(401, ErrorCode.INVALID_CREDENTIALS, _INVALID_CREDENTIALS)
        assert user is not None  # noqa: S101 - _check_password 通過代表有使用者

        await self._limiter.reset("login:account", account)
        user.last_login_at = _now()
        if user.password_hash and password_needs_rehash(user.password_hash):
            user.password_hash = await asyncio.to_thread(hash_password, password)
        tokens = await self._issue(user, client)
        await self._session.commit()
        await self._audit.record(LOGIN_SUCCEEDED, USER_RESOURCE, user.id, user_id=user.id)
        return tokens

    async def _check_password(self, user: User | None, password: str) -> str | None:
        """回傳失敗原因（只寫稽核，不回給使用者）；成功回傳 None。"""
        if user is None:
            await asyncio.to_thread(burn_password_check, password)
            return "user_not_found"
        if not user.password_hash:
            await asyncio.to_thread(burn_password_check, password)
            return "password_not_set"
        if not await asyncio.to_thread(verify_password, user.password_hash, password):
            return "invalid_password"
        if not user.password_login_enabled:
            return "password_login_disabled"
        if user.status != ACTIVE_STATUS:
            return "account_inactive"
        return None

    async def issue_login(self, user: User, client: ClientInfo) -> IssuedTokens:
        """其他登入方式（SSO）驗證通過後共用：更新 last_login_at、發 token 並 commit。

        session 裡對 user 的其他變更（例如寫入 external_subject）會在同一個交易一起 commit。
        """
        user.last_login_at = _now()
        tokens = await self._issue(user, client)
        await self._session.commit()
        return tokens

    async def _issue(self, user: User, client: ClientInfo) -> IssuedTokens:
        roles = await load_role_codes(self._session, user.id)
        access = create_access_token(self._settings, user_id=user.id, roles=roles)
        raw, row = self._new_refresh_row(user.id, client)
        self._session.add(row)
        await self._session.flush()
        return IssuedTokens(
            access_token=access.token,
            expires_in=access.expires_in,
            refresh_token=raw,
            refresh_token_id=row.id,
            user_id=user.id,
        )

    def _new_refresh_row(self, user_id: uuid.UUID, client: ClientInfo) -> tuple[str, RefreshToken]:
        raw = generate_refresh_token()
        row = RefreshToken(
            id=uuid.uuid4(),
            user_id=user_id,
            token_hash=hash_refresh_token(raw),
            expires_at=_now() + timedelta(seconds=self._settings.refresh_token_ttl_seconds),
            user_agent=client.user_agent[:1000] if client.user_agent else None,
            ip=client.ip,
        )
        return raw, row

    # ---- refresh ----
    async def refresh(self, raw_token: str | None, client: ClientInfo) -> IssuedTokens:
        settings = self._settings
        if client.ip:
            await self._limiter.hit(
                "refresh:ip",
                client.ip,
                limit=settings.refresh_rate_limit_ip_max,
                window_seconds=settings.refresh_rate_limit_window_seconds,
            )
        if not raw_token:
            raise _invalid_refresh()

        current = await self._session.scalar(
            select(RefreshToken)
            .where(RefreshToken.token_hash == hash_refresh_token(raw_token))
            .with_for_update()
        )
        if current is None:
            raise _invalid_refresh()

        if current.revoked_at is not None:
            if current.replaced_by is not None:
                revoked = await self._revoke_chain(current.id)
                await self._session.commit()
                await self._audit.record(
                    REFRESH_REUSE_DETECTED,
                    "refresh_token",
                    current.id,
                    {"revoked_count": revoked},
                    user_id=current.user_id,
                )
            raise _invalid_refresh()

        if current.expires_at <= _now():
            raise _invalid_refresh()

        await self._limiter.hit(
            "refresh:account",
            str(current.user_id),
            limit=settings.refresh_rate_limit_account_max,
            window_seconds=settings.refresh_rate_limit_window_seconds,
        )

        user = await self._session.get(User, current.user_id)
        if user is None or user.status != ACTIVE_STATUS:
            current.revoked_at = _now()
            await self._session.commit()
            raise _invalid_refresh()

        tokens = await self._issue(user, client)
        current.revoked_at = _now()
        current.replaced_by = tokens.refresh_token_id
        await self._session.commit()
        return tokens

    async def _revoke_chain(self, start_id: uuid.UUID) -> int:
        """從已輪替的 token 沿 replaced_by 往後撤銷整條鏈，回傳實際撤銷的數量。"""
        result = await self._session.execute(
            text(
                """
                WITH RECURSIVE chain AS (
                    SELECT id, replaced_by FROM refresh_tokens WHERE id = :start_id
                    UNION
                    SELECT rt.id, rt.replaced_by
                    FROM refresh_tokens rt JOIN chain c ON rt.id = c.replaced_by
                )
                UPDATE refresh_tokens SET revoked_at = now()
                WHERE id IN (SELECT id FROM chain) AND revoked_at IS NULL
                RETURNING id
                """
            ),
            {"start_id": start_id},
        )
        return len(result.all())

    # ---- 登出 ----
    async def logout(self, raw_token: str | None) -> None:
        if not raw_token:
            return
        row = await self._session.scalar(
            select(RefreshToken).where(RefreshToken.token_hash == hash_refresh_token(raw_token))
        )
        if row is None:
            return
        if row.revoked_at is None:
            row.revoked_at = _now()
            await self._session.commit()
        await self._audit.record(LOGOUT, USER_RESOURCE, row.user_id, user_id=row.user_id)

    # ---- 修改密碼 ----
    async def change_password(
        self,
        user: User,
        current_password: str,
        new_password: str,
        raw_token: str | None,
    ) -> int:
        """成功回傳被撤銷的其他登入工作階段數量。"""
        ok = bool(user.password_hash) and await asyncio.to_thread(
            verify_password, user.password_hash or "", current_password
        )
        if not ok:
            await self._audit.record(
                PASSWORD_CHANGE_FAILED,
                USER_RESOURCE,
                user.id,
                {"reason": "invalid_current_password"},
            )
            raise AppError(400, ErrorCode.INVALID_CURRENT_PASSWORD, "目前密碼不正確")
        if current_password == new_password:
            raise AppError(422, ErrorCode.VALIDATION_ERROR, "新密碼不可與目前密碼相同")

        user.password_hash = await asyncio.to_thread(hash_password, new_password)
        keep = hash_refresh_token(raw_token) if raw_token else None
        stmt = (
            update(RefreshToken)
            .where(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=func.now())
            .returning(RefreshToken.id)
        )
        if keep is not None:
            stmt = stmt.where(RefreshToken.token_hash != keep)
        revoked = len((await self._session.execute(stmt)).all())
        await self._session.commit()
        await self._audit.record(
            PASSWORD_CHANGED, USER_RESOURCE, user.id, {"revoked_sessions": revoked}
        )
        return revoked
