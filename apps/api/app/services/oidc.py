"""OIDC provider 介面與 Entra ID 實作（規格書 6.2、ADR-0013）。

- `OidcProvider`：SSO 流程只依賴這個介面（discovery、authorization_url、exchange_code、
  verify_id_token），測試注入本機簽發 ID Token 的假 provider，不連外網。
- `EntraProvider`：Entra ID v2.0 端點。discovery 文件與 JWKS 快取在 Redis（TTL 由
  `SSO_METADATA_CACHE_TTL_SECONDS` 設定）；ID Token 的 `kid` 不在快取裡時重抓一次 JWKS
  （金鑰輪替）。
- `decode_id_token`：簽章（只接受 RS256）、issuer、audience、exp、iat、nonce 的共用驗證，
  正式與測試 provider 都走這一段。

驗證失敗一律丟 `OidcError(reason)`；reason 只寫進稽核，不回給使用者。
"""

from __future__ import annotations

import hmac
import json
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlencode

import httpx
import jwt

from app.core.config import Settings

ID_TOKEN_ALGORITHMS = ("RS256",)
ID_TOKEN_LEEWAY_SECONDS = 60
SSO_SCOPES = "openid profile email"


class OidcError(Exception):
    """OIDC 流程失敗；`reason` 是寫進稽核的機器可讀原因。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class OidcMetadata:
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str


@dataclass(frozen=True)
class IdTokenClaims:
    """驗證通過的 ID Token 中平台需要的欄位。"""

    tenant_id: str
    object_id: str
    email: str | None

    @property
    def external_subject(self) -> str:
        """`users.external_subject` 的格式：`<tid>:<oid>`（ADR-0013）。"""
        return f"{self.tenant_id}:{self.object_id}"


class OidcProvider(ABC):
    @abstractmethod
    async def discovery(self) -> OidcMetadata:
        """取得 provider 的 OpenID 設定（可快取）。"""

    @abstractmethod
    async def authorization_url(self, *, state: str, nonce: str, code_challenge: str) -> str:
        """組出導向 provider 授權端點的網址（PKCE S256）。"""

    @abstractmethod
    async def exchange_code(self, *, code: str, code_verifier: str) -> str:
        """用 authorization code＋PKCE verifier 換 token，回傳 ID Token 原文。"""

    @abstractmethod
    async def verify_id_token(self, id_token: str, *, nonce: str) -> IdTokenClaims:
        """驗證 ID Token 簽章、issuer、audience、exp、nonce，回傳平台需要的 claim。"""


def _verify_nonce(payload: dict[str, Any], nonce: str) -> None:
    actual = payload.get("nonce")
    if not isinstance(actual, str) or not hmac.compare_digest(actual, nonce):
        raise OidcError("nonce_mismatch")


def _optional_str(payload: dict[str, Any], key: str) -> str | None:
    value = payload.get(key)
    return value.strip() if isinstance(value, str) and value.strip() else None


def decode_id_token(
    id_token: str,
    jwks: dict[str, Any],
    *,
    issuer: str,
    audience: str,
    nonce: str,
    tenant_id: str | None = None,
) -> IdTokenClaims:
    """以 JWKS 驗證 ID Token；任何失敗都丟 `OidcError`。`tenant_id` 有給時另外比對 `tid`。"""
    try:
        header = jwt.get_unverified_header(id_token)
    except jwt.PyJWTError:
        raise OidcError("malformed_id_token") from None
    if header.get("alg") not in ID_TOKEN_ALGORITHMS:
        raise OidcError("unsupported_algorithm")
    kid = header.get("kid")
    if not isinstance(kid, str):
        raise OidcError("unknown_signing_key")
    try:
        key = jwt.PyJWKSet.from_dict(jwks)[kid]
    except (jwt.PyJWTError, KeyError):
        raise OidcError("unknown_signing_key") from None

    try:
        payload = jwt.decode(
            id_token,
            key,
            algorithms=list(ID_TOKEN_ALGORITHMS),
            audience=audience,
            issuer=issuer,
            leeway=ID_TOKEN_LEEWAY_SECONDS,
            options={"require": ["exp", "iat", "iss", "aud", "sub"]},
        )
    except jwt.ExpiredSignatureError:
        raise OidcError("id_token_expired") from None
    except jwt.InvalidSignatureError:
        raise OidcError("invalid_signature") from None
    except jwt.InvalidIssuerError:
        raise OidcError("invalid_issuer") from None
    except jwt.InvalidAudienceError:
        raise OidcError("invalid_audience") from None
    except jwt.ImmatureSignatureError:
        raise OidcError("id_token_not_yet_valid") from None
    except jwt.PyJWTError:
        raise OidcError("invalid_id_token") from None

    _verify_nonce(payload, nonce)
    tid = _optional_str(payload, "tid")
    oid = _optional_str(payload, "oid")
    if tid is None or oid is None:
        raise OidcError("missing_tid_or_oid")
    if tenant_id is not None and tid.lower() != tenant_id.lower():
        raise OidcError("tenant_mismatch")
    email = _optional_str(payload, "email")
    return IdTokenClaims(tenant_id=tid, object_id=oid, email=email.lower() if email else None)


class MetadataCache(Protocol):
    """discovery／JWKS 快取（正式環境是 RedisManager）。"""

    async def get(self, key: str) -> str | None: ...

    async def set(self, key: str, value: str, *, ttl_seconds: int | None = None) -> bool: ...


class EntraProvider(OidcProvider):
    """Entra ID（v2.0 端點、單一 tenant）。"""

    def __init__(
        self,
        settings: Settings,
        cache: MetadataCache,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not (
            settings.entra_tenant_id and settings.entra_client_id and settings.sso_redirect_uri
        ):
            raise ValueError("EntraProvider 需要 tenant、client_id 與 redirect_uri")
        self._settings = settings
        self._cache = cache
        self._transport = transport
        self._tenant_id = settings.entra_tenant_id
        self._client_id = settings.entra_client_id
        self._redirect_uri = settings.sso_redirect_uri
        prefix = f"{settings.sso_redis_key_prefix}:entra:{self._tenant_id}"
        self._discovery_key = f"{prefix}:discovery"
        self._jwks_key = f"{prefix}:jwks"

    @property
    def discovery_url(self) -> str:
        return (
            f"{self._settings.entra_authority_host}/{self._tenant_id}"
            "/v2.0/.well-known/openid-configuration"
        )

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=self._settings.sso_http_timeout_seconds,
            transport=self._transport,
            follow_redirects=False,
        )

    async def _get_json(self, url: str) -> dict[str, Any]:
        try:
            async with self._client() as client:
                response = await client.get(url, headers={"Accept": "application/json"})
                response.raise_for_status()
                data = response.json()
        except (httpx.HTTPError, ValueError):
            raise OidcError("provider_unavailable") from None
        if not isinstance(data, dict):
            raise OidcError("provider_unavailable")
        return data

    async def _cached_json(self, key: str, url: str, *, refresh: bool = False) -> dict[str, Any]:
        if not refresh:
            raw = await self._cache.get(key)
            if raw is not None:
                cached = json.loads(raw)
                if isinstance(cached, dict):
                    return cached
        data = await self._get_json(url)
        await self._cache.set(
            key, json.dumps(data), ttl_seconds=self._settings.sso_metadata_cache_ttl_seconds
        )
        return data

    async def discovery(self) -> OidcMetadata:
        data = await self._cached_json(self._discovery_key, self.discovery_url)
        try:
            metadata = OidcMetadata(
                issuer=str(data["issuer"]),
                authorization_endpoint=str(data["authorization_endpoint"]),
                token_endpoint=str(data["token_endpoint"]),
                jwks_uri=str(data["jwks_uri"]),
            )
        except KeyError:
            raise OidcError("invalid_discovery_document") from None
        for url in (
            metadata.authorization_endpoint,
            metadata.token_endpoint,
            metadata.jwks_uri,
        ):
            if not url.startswith("https://"):
                raise OidcError("invalid_discovery_document")
        return metadata

    async def authorization_url(self, *, state: str, nonce: str, code_challenge: str) -> str:
        metadata = await self.discovery()
        query = urlencode(
            {
                "client_id": self._client_id,
                "response_type": "code",
                "redirect_uri": self._redirect_uri,
                "response_mode": "query",
                "scope": SSO_SCOPES,
                "state": state,
                "nonce": nonce,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
            }
        )
        return f"{metadata.authorization_endpoint}?{query}"

    async def exchange_code(self, *, code: str, code_verifier: str) -> str:
        metadata = await self.discovery()
        form = {
            "client_id": self._client_id,
            "client_secret": self._settings.entra_client_secret_value,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self._redirect_uri,
            "code_verifier": code_verifier,
            "scope": SSO_SCOPES,
        }
        try:
            async with self._client() as client:
                response = await client.post(
                    metadata.token_endpoint, data=form, headers={"Accept": "application/json"}
                )
                data = response.json()
        except (httpx.HTTPError, ValueError):
            raise OidcError("token_exchange_failed") from None
        if response.status_code != 200 or not isinstance(data, dict):
            raise OidcError("token_exchange_failed")
        id_token = data.get("id_token")
        if not isinstance(id_token, str) or not id_token:
            raise OidcError("id_token_missing")
        return id_token

    async def verify_id_token(self, id_token: str, *, nonce: str) -> IdTokenClaims:
        metadata = await self.discovery()
        jwks = await self._cached_json(self._jwks_key, metadata.jwks_uri)
        try:
            return self._decode(id_token, jwks, metadata, nonce)
        except OidcError as exc:
            if exc.reason != "unknown_signing_key":
                raise
        # kid 不在快取的 JWKS：可能剛輪替金鑰，重抓一次再驗。
        jwks = await self._cached_json(self._jwks_key, metadata.jwks_uri, refresh=True)
        return self._decode(id_token, jwks, metadata, nonce)

    def _decode(
        self, id_token: str, jwks: dict[str, Any], metadata: OidcMetadata, nonce: str
    ) -> IdTokenClaims:
        return decode_id_token(
            id_token,
            jwks,
            issuer=metadata.issuer,
            audience=self._client_id,
            nonce=nonce,
            tenant_id=self._tenant_id,
        )
