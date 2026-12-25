"""統一錯誤格式、Request ID 與請求日誌。

Phase 0 的正式端點都沒有輸入參數，所以在測試用的 app 上掛臨時路由來觸發錯誤。
"""

import json
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from pydantic import BaseModel

from tests.conftest import http_client, make_app


class Login(BaseModel):
    username: str
    password: int


def make_test_app() -> FastAPI:
    """在測試本體內呼叫，日誌才會寫到該測試的 stdout（capsys）。"""
    app = make_app()

    @app.post("/test/validate")
    async def validate(body: Login) -> None: ...

    @app.get("/test/crash")
    async def crash() -> None:
        raise RuntimeError("internal-detail")

    return app


def find_log(output: str, message: str) -> dict[str, Any]:
    entries = [json.loads(line) for line in output.splitlines()]
    matched = [entry for entry in entries if entry["message"] == message]
    assert len(matched) == 1, f"日誌輸出：{output!r}"
    return dict(matched[0])


async def test_unknown_path_uses_error_format() -> None:
    async with http_client(make_test_app()) as client:
        response = await client.get("/no-such-path")

    assert response.status_code == 404
    assert response.json() == {
        "success": False,
        "error": {"code": "NOT_FOUND", "message": "Not Found", "details": []},
    }
    assert UUID(response.headers["X-Request-ID"])


async def test_wrong_method_uses_error_format() -> None:
    async with http_client(make_test_app()) as client:
        response = await client.post("/health/live")

    assert response.status_code == 405
    assert response.json()["error"]["code"] == "METHOD_NOT_ALLOWED"
    assert response.headers["Allow"] == "GET"


async def test_validation_error_uses_error_format_without_echoing_input() -> None:
    async with http_client(make_test_app()) as client:
        response = await client.post("/test/validate", json={"password": "my-secret"})

    assert response.status_code == 422
    error = response.json()["error"]
    assert response.json()["success"] is False
    assert error["code"] == "VALIDATION_ERROR"
    assert [detail["loc"] for detail in error["details"]] == [
        ["body", "username"],
        ["body", "password"],
    ]
    assert "my-secret" not in response.text


async def test_unexpected_exception_hides_details_but_is_logged(
    capsys: pytest.CaptureFixture[str],
) -> None:
    async with http_client(make_test_app()) as client:
        response = await client.get("/test/crash", headers={"X-Request-ID": "trace-1"})

    assert response.status_code == 500
    assert response.json() == {
        "success": False,
        "error": {"code": "INTERNAL_ERROR", "message": "Internal server error", "details": []},
    }
    assert response.headers["X-Request-ID"] == "trace-1"

    crash = find_log(capsys.readouterr().out, "未預期的例外")
    assert "internal-detail" in crash["exception"]
    assert crash["request_id"] == "trace-1"


async def test_request_id_is_echoed_and_logged(
    capsys: pytest.CaptureFixture[str],
) -> None:
    async with http_client(make_test_app()) as client:
        response = await client.get("/health/live?token=abc", headers={"X-Request-ID": "trace-2"})

    assert response.headers["X-Request-ID"] == "trace-2"

    entry = find_log(capsys.readouterr().out, "request")
    assert entry["request_id"] == "trace-2"
    assert entry["level"] == "INFO"
    assert entry["method"] == "GET"
    assert entry["path"] == "/health/live"
    assert entry["status_code"] == 200
    assert entry["duration_ms"] >= 0
    assert entry["time"]
    assert "abc" not in json.dumps(entry)


@pytest.mark.parametrize("bad_id", ["has space", 'quote"', "x" * 129])
async def test_unsafe_request_id_is_replaced(bad_id: str) -> None:
    async with http_client(make_test_app()) as client:
        response = await client.get("/health/live", headers={"X-Request-ID": bad_id})

    assert UUID(response.headers["X-Request-ID"])
