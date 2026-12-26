"""程式碼服務代理的 header 處理（不需要資料庫）：移除憑證與偽造的身分 header、簽章可被驗過。"""

from __future__ import annotations

import pytest
from starlette.datastructures import Headers

from app.core.errors import AppError
from app.services.service_proxy import (
    build_forward_headers,
    filter_response_headers,
    upstream_path,
)
from jb_one_codegen import derive_app_signing_key
from jb_one_codegen.signing import verify_headers

KEY = derive_app_signing_key("platform-secret-0123456789abcdef0123456789", "demo_app")
USER = "11111111-1111-1111-1111-111111111111"
DEPT = "22222222-2222-2222-2222-222222222222"


def _forward(incoming: dict[str, str]) -> dict[str, str]:
    return build_forward_headers(
        Headers(incoming),
        signing_key=KEY,
        user_id=USER,
        department_id=DEPT,
        app_code="demo_app",
        service="report_api",
        request_id="req-1",
    )


def _lower(headers: dict[str, str]) -> set[str]:
    return {name.lower() for name in headers}


def test_credentials_are_never_forwarded() -> None:
    forwarded = _forward(
        {
            "Authorization": "Bearer platform-token",
            "Cookie": "refresh_token=secret",
            "Proxy-Authorization": "Basic abc",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
    )

    assert not _lower(forwarded) & {"authorization", "cookie", "proxy-authorization"}
    # Starlette 的 Headers 會把名稱轉成小寫
    assert forwarded["content-type"] == "application/json"
    assert forwarded["accept"] == "application/json"


def test_forged_identity_headers_are_replaced_by_the_signed_ones() -> None:
    forwarded = _forward(
        {
            "X-JB-One-User-Id": "99999999-9999-9999-9999-999999999999",
            "x-jb-one-signature": "v1=forged",
            "X-JB-One-Anything": "1",
        }
    )

    identity = verify_headers(forwarded, KEY, app_code="demo_app", service="report_api")
    assert identity.user_id == USER
    assert identity.department_id == DEPT
    assert "x-jb-one-anything" not in _lower(forwarded)
    assert "forged" not in " ".join(forwarded.values())
    # 沒有同名但大小寫不同的重複 header
    assert len(_lower(forwarded)) == len(forwarded)


def test_hop_by_hop_headers_and_connection_listed_headers_are_removed() -> None:
    forwarded = _forward(
        {
            "Connection": "keep-alive, X-Custom-Hop",
            "Keep-Alive": "timeout=5",
            "TE": "trailers",
            "Transfer-Encoding": "chunked",
            "Upgrade": "websocket",
            "Trailer": "Expires",
            "Proxy-Authenticate": "Basic",
            "X-Custom-Hop": "1",
            "X-Keep": "yes",
        }
    )

    assert not _lower(forwarded) & {
        "connection",
        "keep-alive",
        "te",
        "transfer-encoding",
        "upgrade",
        "trailer",
        "proxy-authenticate",
        "x-custom-hop",
    }
    assert forwarded["x-keep"] == "yes"


def test_framework_internal_headers_are_not_forwarded() -> None:
    forwarded = _forward(
        {"X-Middleware-Subrequest": "middleware", "X-NextJS-Data": "1", "X-Keep": "yes"}
    )

    assert not any(name.startswith(("x-middleware-", "x-nextjs-")) for name in _lower(forwarded))
    assert forwarded["x-keep"] == "yes"


def test_host_content_length_and_incoming_request_id_are_not_forwarded_as_is() -> None:
    forwarded = _forward(
        {"Host": "platform.example", "Content-Length": "999", "X-Request-ID": "client-supplied"}
    )

    assert "host" not in _lower(forwarded)
    assert "content-length" not in _lower(forwarded)
    assert forwarded["X-Request-ID"] == "req-1"


def test_signed_headers_verify_only_for_the_derived_key_of_that_app() -> None:
    forwarded = _forward({})
    other_key = derive_app_signing_key("platform-secret-0123456789abcdef0123456789", "other_app")

    assert (
        verify_headers(forwarded, KEY, app_code="demo_app", service="report_api").service
        == "report_api"
    )
    with pytest.raises(Exception, match="簽章"):
        verify_headers(forwarded, other_key, app_code="demo_app", service="report_api")


def test_response_filter_drops_cookies_hop_by_hop_and_cors_headers() -> None:
    filtered = filter_response_headers(
        [
            ("Content-Type", "application/json"),
            ("Set-Cookie", "a=1"),
            ("set-cookie", "b=2"),
            ("Connection", "close, X-Hop"),
            ("X-Hop", "1"),
            ("Transfer-Encoding", "chunked"),
            ("Access-Control-Allow-Origin", "*"),
            ("X-Custom", "kept"),
            ("X-Custom", "kept-too"),
        ]
    )

    assert filtered == [
        ("Content-Type", "application/json"),
        ("X-Custom", "kept"),
        ("X-Custom", "kept-too"),
    ]


def test_response_filter_accepts_a_mapping() -> None:
    assert filter_response_headers({"Set-Cookie": "a=1", "X-A": "1"}) == [("X-A", "1")]


def test_upstream_path_is_percent_encoded_and_rejects_dot_segments() -> None:
    assert upstream_path("items/42") == "/items/42"
    assert upstream_path("") == "/"
    assert upstream_path("a b/c?d#e%f") == "/a%20b/c%3Fd%23e%25f"
    assert upstream_path("報表") == "/%E5%A0%B1%E8%A1%A8"
    for bad in ("..", "a/../b", "./a", "a/."):
        with pytest.raises(AppError) as caught:
            upstream_path(bad)
        assert caught.value.status_code == 404
