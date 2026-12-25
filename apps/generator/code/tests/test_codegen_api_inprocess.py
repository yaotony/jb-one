"""api 模板在程序內執行：渲染到暫存目錄、import service.main，用 ASGI 驗證驗章與合約端點。

平台環境已經有 fastapi、pydantic-settings、sqlalchemy，所以預設的 `make test` 就能涵蓋
「驗章 middleware 無簽章、簽章錯、過期各回 401」。
"""

from __future__ import annotations

import importlib
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from jb_one_codegen import render_service

KEY = "test-signing-key-0123456789abcdef0123456789abcdef"
APP = "demo_app"
SERVICE = "report_api"
USER = "11111111-1111-1111-1111-111111111111"
DEPT = "22222222-2222-2222-2222-222222222222"
CONTRACT: dict[str, Any] = {
    "required_secrets": ["ERP_API_KEY"],
    "endpoints": [
        {"method": "GET", "path": "/items", "summary": "列出項目"},
        {"method": "GET", "path": "/items/{item_id}", "summary": "取得項目"},
        {"method": "POST", "path": "/items/{item_id}/approve", "summary": "核可"},
        # 路徑參數的名稱不能蓋掉 stub 內部用的輔助函式
        {"method": "GET", "path": "/misc/{not_implemented}", "summary": "雜項"},
    ],
}


@dataclass(frozen=True)
class Rendered:
    """渲染出來的服務的模組（動態 import，所以都是 Any）。"""

    main: Any
    settings: Any
    signature: Any

    def client(self) -> httpx.AsyncClient:
        settings = self.settings.Settings(
            jb_one_app_code=APP, jb_one_service_name=SERVICE, jb_one_signing_key=KEY
        )
        app = self.main.create_app(settings)
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://svc.test")

    def headers(
        self, key: str = KEY, timestamp: int | None = None, **fields: str
    ) -> dict[str, str]:
        args = {"user_id": USER, "department_id": DEPT, "app_code": APP, "service": SERVICE}
        args.update(fields)
        signed: dict[str, str] = self.signature.sign_headers(key, timestamp=timestamp, **args)
        return signed


@pytest.fixture
def service(tmp_path: Path) -> Iterator[Rendered]:
    for relative, content in render_service("api", SERVICE, CONTRACT).items():
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    root = str(tmp_path / SERVICE)
    sys.path.insert(0, root)
    try:
        yield Rendered(
            main=importlib.import_module("service.main"),
            settings=importlib.import_module("service.settings"),
            signature=importlib.import_module("service.signature"),
        )
    finally:
        sys.path.remove(root)
        for name in [n for n in sys.modules if n == "service" or n.startswith("service.")]:
            del sys.modules[name]


async def test_healthz_needs_no_signature(service: Rendered) -> None:
    async with service.client() as client:
        response = await client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_whoami_without_signature_is_401(service: Rendered) -> None:
    async with service.client() as client:
        response = await client.get("/whoami")

    assert response.status_code == 401
    assert response.json()["success"] is False
    assert response.json()["error"]["code"] == "MISSING_SIGNATURE"


async def test_whoami_with_wrong_signature_is_401(service: Rendered) -> None:
    async with service.client() as client:
        response = await client.get("/whoami", headers=service.headers(key="z" * 40))

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "INVALID_SIGNATURE"


async def test_whoami_with_expired_signature_is_401(service: Rendered) -> None:
    async with service.client() as client:
        response = await client.get(
            "/whoami", headers=service.headers(timestamp=int(time.time()) - 3600)
        )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "SIGNATURE_EXPIRED"


async def test_whoami_with_valid_signature_returns_the_identity(service: Rendered) -> None:
    async with service.client() as client:
        response = await client.get("/whoami", headers=service.headers())

    assert response.status_code == 200
    assert response.json() == {
        "user_id": USER,
        "department_id": DEPT,
        "app_code": APP,
        "service": SERVICE,
    }


async def test_signature_for_another_service_is_rejected(service: Rendered) -> None:
    other = service.headers(service="other_api")
    async with service.client() as client:
        response = await client.get("/whoami", headers=other)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "INVALID_SIGNATURE"


async def test_contract_endpoints_need_a_signature_and_answer_501(service: Rendered) -> None:
    async with service.client() as client:
        unsigned = await client.get("/items")
        signed = await client.get("/items/42", headers=service.headers())
        approve = await client.post("/items/42/approve", headers=service.headers())
        misc = await client.get("/misc/abc", headers=service.headers())
        spec = (await client.get("/openapi.json")).json()

    assert unsigned.status_code == 401
    assert signed.status_code == 501
    assert signed.json()["error"]["code"] == "NOT_IMPLEMENTED"
    assert approve.status_code == 501
    assert misc.status_code == 501
    assert set(spec["paths"]) >= {
        "/items",
        "/items/{item_id}",
        "/items/{item_id}/approve",
        "/whoami",
    }
    assert "post" in spec["paths"]["/items/{item_id}/approve"]


def test_settings_refuse_to_start_without_a_signing_key(service: Rendered) -> None:
    settings_class = service.settings.Settings

    with pytest.raises(ValidationError):
        settings_class(jb_one_app_code=APP, _env_file=None)
    with pytest.raises(ValidationError):
        settings_class(jb_one_app_code=APP, jb_one_signing_key="too-short")
