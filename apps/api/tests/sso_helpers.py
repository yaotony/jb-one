"""SSO 測試共用：本機簽發 RS256 ID Token 的假 OIDC provider 與流程輔助函式（不連外網）。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from fastapi import FastAPI
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.models import AuditLog, User
from app.services.oidc import (
    IdTokenClaims,
    OidcError,
    OidcMetadata,
    OidcProvider,
    decode_id_token,
)
from app.services.sso import pkce_challenge

TENANT_ID = "11111111-2222-3333-4444-555555555555"
CLIENT_ID = "jb-one-test-client"
FRONTEND_URL = "http://frontend.test"
FAKE_IDP = "https://fake-idp.test"
SSO_LOGIN = "/api/v1/auth/sso/login"
SSO_CALLBACK = "/api/v1/auth/sso/callback"
STATE_COOKIE = "jb_one_sso_state"


def generate_rsa_key() -> RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def public_jwks(key: RSAPrivateKey, kid: str) -> dict[str, Any]:
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    jwk.update(kid=kid, alg="RS256", use="sig")
    return {"keys": [jwk]}


def sign_id_token(key: RSAPrivateKey, kid: str, claims: dict[str, Any]) -> str:
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": kid})


def id_token_claims(
    *,
    issuer: str,
    audience: str,
    nonce: str,
    tid: str = TENANT_ID,
    oid: str | None = None,
    email: str | None = None,
    expires_in: int = 3600,
) -> dict[str, Any]:
    now = datetime.now(UTC)
    claims: dict[str, Any] = {
        "iss": issuer,
        "aud": audience,
        "sub": uuid.uuid4().hex,
        "iat": now,
        "nbf": now,
        "exp": now + timedelta(seconds=expires_in),
        "nonce": nonce,
        "tid": tid,
        "oid": oid or str(uuid.uuid4()),
    }
    if email is not None:
        claims["email"] = email
    return claims


@dataclass
class _PendingCode:
    code_challenge: str
    claims: dict[str, Any]
    signing_key: RSAPrivateKey


@dataclass
class FakeProvider(OidcProvider):
    """測試用 provider：授權碼由測試呼叫 `authorize()` 產生，ID Token 以本機 RSA 金鑰簽發。"""

    tenant_id: str = TENANT_ID
    client_id: str = CLIENT_ID
    kid: str = "fake-key-1"
    key: RSAPrivateKey = field(default_factory=generate_rsa_key)
    exchanged: int = 0
    _codes: dict[str, _PendingCode] = field(default_factory=dict)

    @property
    def issuer(self) -> str:
        return f"{FAKE_IDP}/{self.tenant_id}/v2.0"

    async def discovery(self) -> OidcMetadata:
        return OidcMetadata(
            issuer=self.issuer,
            authorization_endpoint=f"{FAKE_IDP}/authorize",
            token_endpoint=f"{FAKE_IDP}/token",
            jwks_uri=f"{FAKE_IDP}/keys",
        )

    async def authorization_url(self, *, state: str, nonce: str, code_challenge: str) -> str:
        query = urlencode(
            {
                "client_id": self.client_id,
                "state": state,
                "nonce": nonce,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
            }
        )
        return f"{FAKE_IDP}/authorize?{query}"

    def authorize(
        self,
        authorization_url: str,
        *,
        oid: str | None = None,
        email: str | None = None,
        signing_key: RSAPrivateKey | None = None,
        code_challenge: str | None = None,
        **overrides: Any,
    ) -> tuple[str, str]:
        """模擬使用者在 IdP 登入成功：回傳（code, state）。overrides 覆寫 ID Token 的 claim。"""
        params = authorization_params(authorization_url)
        claims = id_token_claims(
            issuer=self.issuer,
            audience=self.client_id,
            nonce=params["nonce"],
            tid=self.tenant_id,
            oid=oid,
            email=email,
        )
        claims.update(overrides)
        code = uuid.uuid4().hex
        self._codes[code] = _PendingCode(
            code_challenge=code_challenge or params["code_challenge"],
            claims=claims,
            signing_key=signing_key or self.key,
        )
        return code, params["state"]

    async def exchange_code(self, *, code: str, code_verifier: str) -> str:
        pending = self._codes.pop(code, None)  # 授權碼只能用一次
        if pending is None:
            raise OidcError("invalid_grant")
        if pkce_challenge(code_verifier) != pending.code_challenge:
            raise OidcError("pkce_mismatch")
        self.exchanged += 1
        return sign_id_token(pending.signing_key, self.kid, pending.claims)

    async def verify_id_token(self, id_token: str, *, nonce: str) -> IdTokenClaims:
        return decode_id_token(
            id_token,
            public_jwks(self.key, self.kid),
            issuer=self.issuer,
            audience=self.client_id,
            nonce=nonce,
            tenant_id=self.tenant_id,
        )


def authorization_params(url: str) -> dict[str, str]:
    return {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}


def sso_overrides(**extra: object) -> dict[str, Any]:
    values: dict[str, Any] = {
        "sso_enabled": True,
        "entra_tenant_id": TENANT_ID,
        "entra_client_id": CLIENT_ID,
        "entra_client_secret": "fake-client-secret",
        "sso_redirect_uri": f"http://testserver{SSO_CALLBACK}",
        "frontend_url": FRONTEND_URL,
        "sso_redis_key_prefix": f"jb-one-test-sso:{uuid.uuid4().hex}",
    }
    values.update(extra)
    return values


def install(provider: OidcProvider) -> Any:
    def configure(app: FastAPI) -> None:
        app.state.oidc_provider = provider

    return configure


async def start_sso(client: httpx.AsyncClient, next_path: str | None = None) -> str:
    """呼叫 /sso/login，回傳 302 的授權網址（state cookie 由 client 保存）。"""
    params = {"next": next_path} if next_path is not None else None
    response = await client.get(SSO_LOGIN, params=params)
    assert response.status_code == 302, response.text
    location = response.headers["location"]
    assert location.startswith(f"{FAKE_IDP}/authorize?"), location
    return location


async def callback(
    client: httpx.AsyncClient, *, code: str | None, state: str | None, **extra: str
) -> httpx.Response:
    params = {key: value for key, value in {"code": code, "state": state, **extra}.items() if value}
    return await client.get(SSO_CALLBACK, params=params)


async def sso_login(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    *,
    next_path: str | None = None,
    **authorize_kwargs: Any,
) -> httpx.Response:
    """完整走一次：/sso/login → 假 IdP 授權 → /sso/callback，回傳 callback 的回應。"""
    location = await start_sso(client, next_path)
    code, state = provider.authorize(location, **authorize_kwargs)
    return await callback(client, code=code, state=state)


def error_code_of(response: httpx.Response) -> str | None:
    assert response.status_code == 302, response.text
    location = response.headers["location"]
    assert location.startswith(f"{FRONTEND_URL}/login?"), location
    return authorization_params(location).get("error")


async def set_external_subject(database_url: str, user_id: uuid.UUID, value: str | None) -> None:
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                update(User).where(User.id == user_id).values(external_subject=value)
            )
    finally:
        await engine.dispose()


async def load_user(database_url: str, user_id: uuid.UUID) -> User:
    engine = create_async_engine(database_url)
    try:
        async with AsyncSession(engine) as session:
            user = await session.get(User, user_id)
    finally:
        await engine.dispose()
    assert user is not None
    return user


async def audit_for_request(database_url: str, response: httpx.Response) -> list[AuditLog]:
    """依回應的 X-Request-ID 找出這個請求寫入的稽核紀錄。"""
    request_id = response.headers["X-Request-ID"]
    engine = create_async_engine(database_url)
    try:
        async with AsyncSession(engine) as session:
            stmt = (
                select(AuditLog)
                .where(AuditLog.request_id == request_id)
                .order_by(AuditLog.created_at)
            )
            return list((await session.scalars(stmt)).all())
    finally:
        await engine.dispose()


def failure_reasons(rows: list[AuditLog]) -> list[str]:
    return [str(row.details.get("reason")) for row in rows if row.action == "auth.sso.failed"]


def new_oid() -> str:
    return str(uuid.uuid4())
