"""n8n 編輯器反向代理的認證與轉發（P6-a，#69）。

瀏覽器整頁打開 n8n 編輯器時帶不了 `Authorization` header，所以分兩步：

1. 前端用 access token 呼叫 `POST /api/v1/automation/editor-session`（需要 `automation.manage`），
   拿到一次性 ticket（Redis GETDEL、預設 60 秒）組成的網址 `/api/v1/automation/n8n/?jb_ticket=…`；
2. 瀏覽器開這個網址：API 換掉 ticket、設定 httpOnly session cookie
   （只送到 `/api/v1/automation/n8n`，SameSite=Strict，預設 1 小時），303 轉到不帶 ticket
   的同一個網址。之後 n8n 編輯器的每個請求都靠這個 cookie 認證，
   **每次都從資料庫重新讀權限**（角色被拿掉立刻 403、帳號停用 401）。

轉發：去掉 hop-by-hop header、平台的 `Authorization` 與平台自己的 cookie，加上 `X-Forwarded-*`；
n8n 回應的 `Set-Cookie: Path=/` 改成代理路徑、`Location` 指回代理路徑。不支援 WebSocket
（n8n 設 `N8N_PUSH_BACKEND=sse`，推播走一般的串流 HTTP）。
"""

from __future__ import annotations

import json
import re
import secrets
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import jwt
from fastapi import FastAPI
from redis.asyncio import Redis

from app.core.config import Settings

PROXY_PREFIX = "/api/v1/automation/n8n"
TICKET_PARAM = "jb_ticket"
SESSION_COOKIE = "jb_one_n8n"
SESSION_TOKEN_TYPE = "n8n_proxy"  # noqa: S105 - token 種類名稱，不是密碼
SESSION_AUDIENCE = "jb-one:n8n-proxy"

# RFC 9110 hop-by-hop 與不該轉發的 header（小寫）
HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)
_DROP_REQUEST_HEADERS = HOP_BY_HOP | {
    "host",
    "authorization",
    "cookie",
    "content-length",
    "x-forwarded-for",
    "x-forwarded-proto",
    "x-forwarded-host",
}
_DROP_RESPONSE_HEADERS = HOP_BY_HOP | {"set-cookie", "location", "server"}
_ROOT_COOKIE_PATH = re.compile(r";\s*path=/\s*(?=;|$)", re.IGNORECASE)


# ---- 一次性 ticket ----


def _ticket_key(settings: Settings, ticket: str) -> str:
    return f"{settings.automation_redis_key_prefix}:n8n-ticket:{ticket}"


async def issue_ticket(redis: Redis, settings: Settings, user_id: uuid.UUID) -> str:
    ticket = secrets.token_urlsafe(32)
    await redis.set(
        _ticket_key(settings, ticket),
        json.dumps({"user_id": str(user_id)}),
        ex=settings.n8n_proxy_ticket_ttl_seconds,
    )
    return ticket


async def consume_ticket(redis: Redis, settings: Settings, ticket: str) -> uuid.UUID | None:
    """取出並刪除 ticket；不存在、已用過、已過期或格式不對都回 None。"""
    if not ticket or len(ticket) > 128:
        return None
    raw = await redis.getdel(_ticket_key(settings, ticket))
    if raw is None:
        return None
    try:
        return uuid.UUID(json.loads(raw)["user_id"])
    except (ValueError, KeyError, TypeError):
        return None


# ---- session cookie ----


def create_session_token(settings: Settings, user_id: uuid.UUID) -> str:
    now = datetime.now(UTC)
    claims: dict[str, object] = {
        "sub": str(user_id),
        "type": SESSION_TOKEN_TYPE,
        "aud": SESSION_AUDIENCE,
        "iss": settings.jwt_issuer,
        "iat": now,
        "exp": now + timedelta(seconds=settings.n8n_proxy_session_ttl_seconds),
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(claims, settings.jwt_secret_value, algorithm=settings.jwt_algorithm)


def decode_session_token(settings: Settings, token: str) -> uuid.UUID | None:
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret_value,
            algorithms=[settings.jwt_algorithm],
            audience=SESSION_AUDIENCE,
            issuer=settings.jwt_issuer,
            options={"require": ["exp", "iat", "sub", "iss", "aud"]},
        )
        if payload.get("type") != SESSION_TOKEN_TYPE:
            return None
        return uuid.UUID(str(payload["sub"]))
    except (jwt.PyJWTError, ValueError, KeyError):
        return None


# ---- 轉發 ----


def n8n_client(app: FastAPI) -> httpx.AsyncClient:
    """共用的 httpx client（lifespan 結束時關閉）；測試可先放一個指向假 n8n 的 client。"""
    client: httpx.AsyncClient | None = getattr(app.state, "n8n_client", None)
    if client is None:
        settings: Settings = app.state.settings
        client = httpx.AsyncClient(
            base_url=settings.n8n_internal_url,
            timeout=settings.n8n_proxy_timeout_seconds,
            follow_redirects=False,
        )
        app.state.n8n_client = client
    return client


def platform_cookie_names(settings: Settings) -> frozenset[str]:
    return frozenset({SESSION_COOKIE, settings.auth_cookie_name, settings.sso_state_cookie_name})


def filter_cookie_header(value: str, drop: frozenset[str]) -> str:
    """去掉平台自己的 cookie（refresh token、代理 session），只把 n8n 的 cookie 轉過去。"""
    kept = []
    for part in value.split(";"):
        name = part.split("=", 1)[0].strip()
        if name and name not in drop:
            kept.append(part.strip())
    return "; ".join(kept)


def upstream_headers(
    headers: list[tuple[str, str]],
    *,
    drop_cookies: frozenset[str],
    client_ip: str | None,
    scheme: str,
    host: str | None,
) -> dict[str, str]:
    result: dict[str, str] = {}
    for name, value in headers:
        lowered = name.lower()
        if lowered in _DROP_REQUEST_HEADERS:
            continue
        result[lowered] = value
    cookies = [value for name, value in headers if name.lower() == "cookie"]
    if cookies:
        filtered = filter_cookie_header("; ".join(cookies), drop_cookies)
        if filtered:
            result["cookie"] = filtered
    if client_ip:
        result["x-forwarded-for"] = client_ip
    result["x-forwarded-proto"] = scheme
    if host:
        result["x-forwarded-host"] = host
    return result


def rewrite_set_cookie(value: str) -> str:
    """n8n 設在 `Path=/` 的 cookie 改成只送到代理路徑（不讓 n8n 的 cookie 跑到其他 API）。"""
    return _ROOT_COOKIE_PATH.sub(f"; Path={PROXY_PREFIX}/", value)


def rewrite_location(value: str, internal_url: str) -> str:
    internal = internal_url.rstrip("/")
    if value.startswith(internal):
        value = value[len(internal) :] or "/"
    if value.startswith("/") and not value.startswith("//") and not value.startswith(PROXY_PREFIX):
        return PROXY_PREFIX + value
    return value


def downstream_headers(response: httpx.Response, internal_url: str) -> list[tuple[str, str]]:
    result: list[tuple[str, str]] = []
    for name, value in response.headers.multi_items():
        lowered = name.lower()
        if lowered == "set-cookie":
            result.append(("set-cookie", rewrite_set_cookie(value)))
        elif lowered == "location":
            result.append(("location", rewrite_location(value, internal_url)))
        elif lowered not in _DROP_RESPONSE_HEADERS:
            result.append((lowered, value))
    return result
