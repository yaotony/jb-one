"""外部連線的「測試連線」（P6-d，#61）。

只確認連得上、認證過得了，**不做任何有副作用的事**：HTTP 只送 HEAD／GET、SMTP 只握手登入不寄信、
資料庫只跑 `SELECT 1`；唯一例外是 Teams，會送一則測試訊息（沒有別的方式驗證 webhook）。

SSRF 防護（四種類型都先過這關，MSSQL 因為不連網而略過）：
- 主機名稱（小寫）在 `INTEGRATIONS_BLOCKED_HOSTS`（預設含平台內部服務名稱）
  或以 `.localhost` 結尾 → 拒絕。
- 主機解析出的任一位址落在 loopback、link-local（含雲端 metadata 169.254.169.254）、`0.0.0.0/8`、
  `::`，或 `::ffff:` 映射到上述範圍 → 拒絕。**私有網段（10/8、172.16/12、192.168/16）放行**，
  因為企業內網的 API 與資料庫正是這個功能要連的對象。
- HTTP 不跟隨轉址（避免被轉到內部位址）。
已知限制（寫在 docs/SECURITY.md）：解析與實際連線之間有 DNS rebinding 的時間差（TOCTOU）。

所有失敗都轉成不含憑證的中文訊息；`scrub_probe_message` 再把訊息裡的 secret 與常見金鑰樣式遮掉。
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import smtplib
import socket
import ssl
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, Protocol
from urllib.parse import urlsplit

import asyncpg
import httpx

from app.core.config import IntegrationsSettings
from app.services.log_sanitizer import REDACTED, scrub_secrets

Resolver = Callable[[str, int], Awaitable[list[str]]]

BLOCKED_MESSAGE = "目標位址不允許（loopback、link-local 或平台內部服務）"
_UNRESOLVED_MESSAGE = "無法解析主機名稱"
_TAIPEI = timezone(timedelta(hours=8))
_BLOCKED_NETWORKS = tuple(
    ipaddress.ip_network(cidr)
    for cidr in (
        "127.0.0.0/8",
        "::1/128",
        "169.254.0.0/16",
        "fe80::/10",
        "0.0.0.0/8",
        "::/128",
    )
)


class BlockedTargetError(Exception):
    """目標位址不允許；訊息直接回給使用者。"""


class SmtpLike(Protocol):
    def ehlo(self) -> Any: ...
    def starttls(self, *, context: ssl.SSLContext | None = None) -> Any: ...
    def login(self, user: str, password: str) -> Any: ...
    def quit(self) -> Any: ...
    def close(self) -> Any: ...


class PgConnectionLike(Protocol):
    async def fetchval(self, query: str) -> Any: ...
    async def close(self) -> None: ...


SmtpFactory = Callable[[str, int, float], SmtpLike]
PgConnect = Callable[..., Awaitable[PgConnectionLike]]


@dataclass
class ProbeResult:
    ok: bool
    message: str
    latency_ms: int | None = None


def scrub_probe_message(message: str, secret: str | None) -> str:
    """測試訊息輸出前的最後一道遮罩：secret 原文（≥4 字元）與常見金鑰樣式。"""
    if secret and len(secret) >= 4:
        message = message.replace(secret, REDACTED)
    return scrub_secrets(message)


async def _default_resolver(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


def _default_smtp(host: str, port: int, timeout: float) -> SmtpLike:
    return smtplib.SMTP(host, port, timeout=timeout, local_hostname="jb-one")


def _default_smtp_ssl(host: str, port: int, timeout: float) -> SmtpLike:
    return smtplib.SMTP_SSL(
        host,
        port,
        timeout=timeout,
        local_hostname="jb-one",
        context=ssl.create_default_context(),
    )


async def _default_pg_connect(**kwargs: Any) -> PgConnectionLike:
    connection: PgConnectionLike = await asyncpg.connect(**kwargs)
    return connection


def _normalize_host(host: str) -> str:
    return host.strip().strip("[]").rstrip(".").lower()


def _ip_blocked(raw: str) -> bool:
    try:
        address = ipaddress.ip_address(raw.split("%", 1)[0])
    except ValueError:
        return True  # 解析出看不懂的位址：保守拒絕
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return any(address in network for network in _BLOCKED_NETWORKS)


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return False
    return True


class ConnectionProber:
    def __init__(
        self,
        settings: IntegrationsSettings,
        *,
        resolver: Resolver | None = None,
        http_transport: httpx.AsyncBaseTransport | None = None,
        smtp_factory: SmtpFactory | None = None,
        smtp_ssl_factory: SmtpFactory | None = None,
        pg_connect: PgConnect | None = None,
    ) -> None:
        self._timeout = settings.integrations_test_timeout_seconds
        self._blocked_hosts = settings.blocked_host_set
        self._resolver = resolver or _default_resolver
        self._http_transport = http_transport
        self._smtp_factory = smtp_factory or _default_smtp
        self._smtp_ssl_factory = smtp_ssl_factory or _default_smtp_ssl
        self._pg_connect = pg_connect or _default_pg_connect

    # ---- 給通知寄送與外部連線代呼叫（#63）共用的依賴（測試換成假的就一起換掉）----

    @property
    def http_transport(self) -> httpx.AsyncBaseTransport | None:
        return self._http_transport

    def smtp_client(self, security: str, host: str, port: int, timeout: float) -> SmtpLike:
        factory = self._smtp_ssl_factory if security == "ssl" else self._smtp_factory
        return factory(host, port, timeout)

    # ---- SSRF ----

    async def ensure_allowed(self, host: str, port: int) -> None:
        """目標不允許時丟 `BlockedTargetError`（`probe` 會轉成失敗結果）；解析失敗同樣視為失敗。"""
        name = _normalize_host(host)
        if not name:
            raise BlockedTargetError(_UNRESOLVED_MESSAGE)
        if name in self._blocked_hosts or name == "localhost" or name.endswith(".localhost"):
            raise BlockedTargetError(BLOCKED_MESSAGE)
        if _is_ip_literal(name):
            if _ip_blocked(name):
                raise BlockedTargetError(BLOCKED_MESSAGE)
            return
        try:
            addresses = await self._resolver(name, port)
        except (OSError, UnicodeError):
            raise BlockedTargetError(_UNRESOLVED_MESSAGE) from None
        if not addresses:
            raise BlockedTargetError(_UNRESOLVED_MESSAGE)
        if any(_ip_blocked(address) for address in addresses):
            raise BlockedTargetError(BLOCKED_MESSAGE)

    # ---- 入口 ----

    async def probe(
        self, type: str, config: dict[str, Any], secret: str | None, *, name: str
    ) -> ProbeResult:
        started = time.monotonic()
        try:
            result = await self._dispatch(type, config, secret, name)
        except BlockedTargetError as exc:
            result = ProbeResult(False, str(exc))
        except Exception as exc:
            result = ProbeResult(False, f"測試連線失敗（{type_name(exc)}）")
        if result.latency_ms is None and result.ok:
            result.latency_ms = int((time.monotonic() - started) * 1000)
        result.message = scrub_probe_message(result.message, secret)
        return result

    async def _dispatch(
        self, type: str, config: dict[str, Any], secret: str | None, name: str
    ) -> ProbeResult:
        if type == "http":
            return await self._probe_http(config, secret)
        if type == "smtp":
            return await self._probe_smtp(config, secret)
        if type == "teams_webhook":
            return await self._probe_teams(name, secret)
        if type == "database":
            return await self._probe_database(config, secret)
        return ProbeResult(False, "不支援的連線類型")

    def _timeout_message(self) -> str:
        return f"連線逾時（{self._timeout:g} 秒）"

    def _client(self, *, verify: bool = True) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=self._http_transport,
            timeout=self._timeout,
            follow_redirects=False,
            verify=verify,
        )

    @staticmethod
    def _http_error_message(exc: httpx.HTTPError) -> str:
        if isinstance(exc, httpx.ConnectError):
            text = str(exc).upper()
            if "CERTIFICATE" in text or "SSL" in text or "TLS" in text:
                return "TLS 憑證驗證失敗，請確認憑證或關閉「驗證 TLS」"
            return "無法連線到目標主機（拒絕連線或網路不通）"
        if isinstance(exc, httpx.TooManyRedirects):
            return "轉址次數過多"
        return "連線失敗（網路錯誤）"

    # ---- http ----

    async def _probe_http(self, config: dict[str, Any], secret: str | None) -> ProbeResult:
        base_url = str(config["base_url"])
        parts = urlsplit(base_url)
        host = parts.hostname or ""
        port = parts.port or (443 if parts.scheme == "https" else 80)
        await self.ensure_allowed(host, port)

        headers: dict[str, str] = {}
        auth: httpx.Auth | None = None
        mode = config.get("auth_mode", "none")
        if mode == "api_key_header" and secret:
            headers[str(config["header_name"])] = secret
        elif mode == "bearer" and secret:
            headers["Authorization"] = f"Bearer {secret}"
        elif mode == "basic" and secret is not None:
            auth = httpx.BasicAuth(str(config.get("username", "")), secret)

        started = time.monotonic()
        try:
            async with self._client(verify=bool(config.get("verify_tls", True))) as client:
                try:
                    response = await client.request("HEAD", base_url, headers=headers, auth=auth)
                    use_get = response.status_code in (405, 501)
                except httpx.TimeoutException:
                    raise
                except httpx.HTTPError:
                    use_get = True
                if use_get:
                    response = await client.request("GET", base_url, headers=headers, auth=auth)
        except httpx.TimeoutException:
            return ProbeResult(False, self._timeout_message())
        except httpx.HTTPError as exc:
            return ProbeResult(False, self._http_error_message(exc))
        latency = int((time.monotonic() - started) * 1000)
        code = response.status_code
        if 200 <= code < 400:
            return ProbeResult(True, f"連線成功（HTTP {code}）", latency)
        if code in (401, 403):
            return ProbeResult(
                False, f"連得到伺服器，但認證被拒（HTTP {code}），請確認憑證", latency
            )
        return ProbeResult(False, f"連得到伺服器，但回應 HTTP {code}", latency)

    # ---- smtp ----

    async def _probe_smtp(self, config: dict[str, Any], secret: str | None) -> ProbeResult:
        host = str(config["host"])
        port = int(config.get("port", 587))
        await self.ensure_allowed(host, port)
        security = str(config.get("security", "starttls"))
        username = config.get("username")
        factory = self._smtp_ssl_factory if security == "ssl" else self._smtp_factory
        timeout = self._timeout

        def run() -> None:
            client = factory(host, port, timeout)
            try:
                client.ehlo()
                if security == "starttls":
                    client.starttls(context=ssl.create_default_context())
                    client.ehlo()
                if username:
                    client.login(str(username), secret or "")
                client.quit()
            finally:
                with contextlib.suppress(Exception):  # 關閉失敗不影響測試結果
                    client.close()

        started = time.monotonic()
        try:
            await asyncio.wait_for(asyncio.to_thread(run), timeout + 2)
        except TimeoutError:
            return ProbeResult(False, self._timeout_message())
        except smtplib.SMTPAuthenticationError:
            return ProbeResult(False, "連得到伺服器，但登入被拒，請確認帳號與密碼")
        except smtplib.SMTPNotSupportedError:
            return ProbeResult(False, "伺服器不支援所選的加密方式或登入機制")
        except ssl.SSLError:
            return ProbeResult(False, "TLS 協商失敗，請確認加密方式與埠號")
        except smtplib.SMTPException:
            return ProbeResult(False, "SMTP 通訊失敗，請確認主機、埠號與加密方式")
        except OSError:
            return ProbeResult(False, "無法連線到目標主機（拒絕連線或網路不通）")
        return ProbeResult(
            True,
            "連線成功（SMTP 握手與登入正常，未寄信）",
            int((time.monotonic() - started) * 1000),
        )

    # ---- teams ----

    async def _probe_teams(self, name: str, secret: str | None) -> ProbeResult:
        url = secret or ""
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname:
            return ProbeResult(False, "Webhook URL 必須是 https:// 開頭的網址")
        await self.ensure_allowed(parts.hostname, parts.port or 443)
        stamp = datetime.now(UTC).astimezone(_TAIPEI).strftime("%Y-%m-%d %H:%M (UTC+8)")
        body = {"text": f"jb-one 測試訊息：外部連線「{name}」設定成功（{stamp}）"}
        started = time.monotonic()
        try:
            async with self._client() as client:
                response = await client.post(url, json=body)
        except httpx.TimeoutException:
            return ProbeResult(False, self._timeout_message())
        except httpx.HTTPError as exc:
            return ProbeResult(False, self._http_error_message(exc))
        latency = int((time.monotonic() - started) * 1000)
        if 200 <= response.status_code < 300:
            return ProbeResult(True, f"測試訊息已送出（HTTP {response.status_code}）", latency)
        return ProbeResult(False, f"Webhook 回應 HTTP {response.status_code}，訊息未送出", latency)

    # ---- database ----

    async def _probe_database(self, config: dict[str, Any], secret: str | None) -> ProbeResult:
        if config.get("kind") == "mssql":
            return ProbeResult(False, "尚未支援 MSSQL 連線測試")
        host = str(config["host"])
        port = int(config["port"])
        await self.ensure_allowed(host, port)
        ssl_mode = str(config.get("ssl_mode", "prefer"))
        ssl_arg: bool | str = False if ssl_mode == "disable" else ssl_mode
        started = time.monotonic()
        connection: PgConnectionLike | None = None
        try:
            connection = await self._pg_connect(
                host=host,
                port=port,
                user=str(config["username"]),
                password=secret,
                database=str(config["database"]),
                timeout=self._timeout,
                ssl=ssl_arg,
            )
            value = await asyncio.wait_for(connection.fetchval("SELECT 1"), self._timeout)
        except TimeoutError:
            return ProbeResult(False, self._timeout_message())
        except asyncpg.InvalidPasswordError:
            return ProbeResult(False, "連得到資料庫，但帳號或密碼被拒")
        except asyncpg.InvalidCatalogNameError:
            return ProbeResult(False, "連得到資料庫伺服器，但資料庫名稱不存在")
        except asyncpg.PostgresError as exc:
            return ProbeResult(False, f"資料庫回應錯誤（{exc.sqlstate or '未知'}）")
        except (OSError, ssl.SSLError):
            return ProbeResult(False, "無法連線到資料庫（拒絕連線、網路不通或 SSL 失敗）")
        finally:
            if connection is not None:
                with contextlib.suppress(Exception):  # 關閉失敗不影響測試結果
                    await connection.close()
        latency = int((time.monotonic() - started) * 1000)
        if value == 1:
            return ProbeResult(True, "連線成功（SELECT 1）", latency)
        return ProbeResult(False, "資料庫回應異常", latency)


def type_name(exc: BaseException) -> str:
    return type(exc).__name__
