"""SSO 不需要資料庫的單元測試：next 路徑、PKCE、ID Token 驗證、Settings、EntraProvider。

EntraProvider 用 httpx.MockTransport 與記憶體快取測試，不連外部網路。
"""

from __future__ import annotations

import base64
import hashlib
import json
import uuid
from typing import Any
from urllib.parse import parse_qs

import httpx
import jwt
import pytest
from pydantic import ValidationError

from app.services.oidc import EntraProvider, OidcError, decode_id_token
from app.services.sso import pkce_challenge, safe_next_path
from tests.conftest import ClientFactory, build_settings
from tests.sso_helpers import (
    CLIENT_ID,
    TENANT_ID,
    generate_rsa_key,
    id_token_claims,
    public_jwks,
    sign_id_token,
    sso_overrides,
)

ISSUER = f"https://login.microsoftonline.com/{TENANT_ID}/v2.0"
KEY = generate_rsa_key()
KID = "kid-1"


# ---- next 路徑與 PKCE ----


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "/"),
        ("", "/"),
        ("/projects/1?tab=a", "/projects/1?tab=a"),
        ("//evil.example", "/"),
        ("https://evil.example", "/"),
        ("projects", "/"),
        ("/\\evil.example", "/"),
        ("/a\r\nSet-Cookie: x", "/"),
        ("/" + "a" * 600, "/"),
    ],
)
def test_safe_next_path(value: str | None, expected: str) -> None:
    assert safe_next_path(value) == expected


def test_pkce_challenge_is_unpadded_base64url_sha256() -> None:
    verifier = "a" * 64
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    challenge = pkce_challenge(verifier)
    assert challenge == expected.decode().rstrip("=")
    assert "=" not in challenge
    assert len(challenge) == 43


# ---- decode_id_token ----


def _decode(token: str, *, nonce: str = "n-1", tenant_id: str | None = TENANT_ID) -> Any:
    return decode_id_token(
        token,
        public_jwks(KEY, KID),
        issuer=ISSUER,
        audience=CLIENT_ID,
        nonce=nonce,
        tenant_id=tenant_id,
    )


def test_decode_valid_token_returns_external_subject_and_lowercase_email() -> None:
    oid = str(uuid.uuid4())
    claims = id_token_claims(
        issuer=ISSUER, audience=CLIENT_ID, nonce="n-1", oid=oid, email="Someone@Example.COM"
    )
    result = _decode(sign_id_token(KEY, KID, claims))
    assert result.external_subject == f"{TENANT_ID}:{oid}"
    assert result.email == "someone@example.com"


def test_hs256_token_is_rejected() -> None:
    claims = id_token_claims(issuer=ISSUER, audience=CLIENT_ID, nonce="n-1")
    token = jwt.encode(claims, "x" * 32, algorithm="HS256", headers={"kid": KID})
    with pytest.raises(OidcError) as exc:
        _decode(token)
    assert exc.value.reason == "unsupported_algorithm"


def test_unknown_kid_is_rejected() -> None:
    claims = id_token_claims(issuer=ISSUER, audience=CLIENT_ID, nonce="n-1")
    with pytest.raises(OidcError) as exc:
        _decode(sign_id_token(KEY, "other-kid", claims))
    assert exc.value.reason == "unknown_signing_key"


def test_missing_oid_is_rejected() -> None:
    claims = id_token_claims(issuer=ISSUER, audience=CLIENT_ID, nonce="n-1")
    del claims["oid"]
    with pytest.raises(OidcError) as exc:
        _decode(sign_id_token(KEY, KID, claims))
    assert exc.value.reason == "missing_tid_or_oid"


def test_missing_nonce_is_rejected() -> None:
    claims = id_token_claims(issuer=ISSUER, audience=CLIENT_ID, nonce="n-1")
    del claims["nonce"]
    with pytest.raises(OidcError) as exc:
        _decode(sign_id_token(KEY, KID, claims))
    assert exc.value.reason == "nonce_mismatch"


def test_garbage_token_is_rejected() -> None:
    with pytest.raises(OidcError) as exc:
        _decode("not-a-jwt")
    assert exc.value.reason == "malformed_id_token"


# ---- Settings ----


def test_sso_enabled_requires_entra_settings() -> None:
    with pytest.raises(ValidationError) as exc:
        build_settings(sso_enabled=True)
    message = str(exc.value)
    for name in ("ENTRA_TENANT_ID", "ENTRA_CLIENT_ID", "ENTRA_CLIENT_SECRET", "SSO_REDIRECT_URI"):
        assert name in message


def test_tenant_id_must_be_guid() -> None:
    with pytest.raises(ValidationError, match="GUID"):
        build_settings(**sso_overrides(entra_tenant_id="organizations"))


def test_frontend_url_must_not_end_with_slash() -> None:
    with pytest.raises(ValidationError):
        build_settings(frontend_url="http://localhost:3000/")


def test_sso_disabled_by_default() -> None:
    settings = build_settings()
    assert settings.sso_enabled is False


async def test_disabled_endpoints_return_404_without_services(make_client: ClientFactory) -> None:
    async with make_client() as client:
        response = await client.get("/api/v1/auth/sso/login")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "SSO_DISABLED"


# ---- EntraProvider（MockTransport，不連外網）----


class MemoryCache:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.ttls: dict[str, int | None] = {}

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def set(self, key: str, value: str, *, ttl_seconds: int | None = None) -> bool:
        self.values[key] = value
        self.ttls[key] = ttl_seconds
        return True


class FakeEntra:
    """模擬 Entra 的 discovery、JWKS、token 端點。"""

    authority = "https://login.microsoftonline.com"

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.jwks = public_jwks(KEY, KID)
        self.token_status = 200
        self.token_forms: list[dict[str, list[str]]] = []
        self.id_token = ""

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append(path)
        base = f"{self.authority}/{TENANT_ID}"
        if path.endswith("/.well-known/openid-configuration"):
            return httpx.Response(
                200,
                json={
                    "issuer": ISSUER,
                    "authorization_endpoint": f"{base}/oauth2/v2.0/authorize",
                    "token_endpoint": f"{base}/oauth2/v2.0/token",
                    "jwks_uri": f"{self.authority}/{TENANT_ID}/discovery/v2.0/keys",
                },
            )
        if path.endswith("/discovery/v2.0/keys"):
            return httpx.Response(200, json=self.jwks)
        if path.endswith("/oauth2/v2.0/token"):
            self.token_forms.append(parse_qs(request.content.decode()))
            if self.token_status != 200:
                return httpx.Response(self.token_status, json={"error": "invalid_grant"})
            return httpx.Response(200, json={"id_token": self.id_token, "token_type": "Bearer"})
        return httpx.Response(404)


def _entra(fake: FakeEntra, cache: MemoryCache | None = None) -> tuple[EntraProvider, MemoryCache]:
    cache = cache or MemoryCache()
    settings = build_settings(
        **sso_overrides(
            sso_redirect_uri="https://jb-one.example/api/v1/auth/sso/callback",
            sso_metadata_cache_ttl_seconds=1800,
        )
    )
    provider = EntraProvider(settings, cache, transport=httpx.MockTransport(fake.handler))
    return provider, cache


async def test_entra_authorization_url_uses_pkce_and_caches_discovery() -> None:
    fake = FakeEntra()
    provider, cache = _entra(fake)
    url = await provider.authorization_url(state="s-1", nonce="n-1", code_challenge="c-1")
    await provider.discovery()

    assert url.startswith(f"https://login.microsoftonline.com/{TENANT_ID}/oauth2/v2.0/authorize?")
    params = {key: values[0] for key, values in parse_qs(url.split("?", 1)[1]).items()}
    assert params == {
        "client_id": CLIENT_ID,
        "response_type": "code",
        "redirect_uri": "https://jb-one.example/api/v1/auth/sso/callback",
        "response_mode": "query",
        "scope": "openid profile email",
        "state": "s-1",
        "nonce": "n-1",
        "code_challenge": "c-1",
        "code_challenge_method": "S256",
    }
    assert fake.calls == [f"/{TENANT_ID}/v2.0/.well-known/openid-configuration"]
    assert list(cache.ttls.values()) == [1800]


async def test_entra_exchange_and_verify_with_jwks_rotation() -> None:
    fake = FakeEntra()
    provider, cache = _entra(fake)
    # 快取裡是舊的 JWKS（沒有目前的 kid）：驗證時要重抓一次
    old_jwks = public_jwks(generate_rsa_key(), "old-kid")
    await provider.discovery()
    jwks_key = next(key for key in cache.values if key.endswith(":discovery")).replace(
        ":discovery", ":jwks"
    )
    cache.values[jwks_key] = json.dumps(old_jwks)
    oid = str(uuid.uuid4())
    fake.id_token = sign_id_token(
        KEY,
        KID,
        id_token_claims(issuer=ISSUER, audience=CLIENT_ID, nonce="n-1", oid=oid, email="a@b.c"),
    )

    id_token = await provider.exchange_code(code="code-1", code_verifier="verifier-1")
    claims = await provider.verify_id_token(id_token, nonce="n-1")

    assert claims.external_subject == f"{TENANT_ID}:{oid}"
    form = fake.token_forms[0]
    assert form["grant_type"] == ["authorization_code"]
    assert form["code"] == ["code-1"]
    assert form["code_verifier"] == ["verifier-1"]
    assert form["client_secret"] == ["fake-client-secret"]
    assert json.loads(cache.values[jwks_key]) == fake.jwks


async def test_entra_token_endpoint_error_is_reported() -> None:
    fake = FakeEntra()
    fake.token_status = 400
    provider, _ = _entra(fake)
    with pytest.raises(OidcError) as exc:
        await provider.exchange_code(code="bad", code_verifier="v")
    assert exc.value.reason == "token_exchange_failed"


async def test_entra_unreachable_is_reported() -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    settings = build_settings(**sso_overrides())
    provider = EntraProvider(settings, MemoryCache(), transport=httpx.MockTransport(broken))
    with pytest.raises(OidcError) as exc:
        await provider.discovery()
    assert exc.value.reason == "provider_unavailable"
