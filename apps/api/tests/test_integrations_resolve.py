"""內部 resolve 端點：只認 HMAC 簽章；允許清單、停用、重放、稽核、no-store。"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx
import pytest

from app.core.permissions import IT_ADMIN
from tests.admin_helpers import token_for
from tests.conftest import (
    TEST_INTERNAL_SECRET,
    AccountFixture,
    ClientFactory,
    create_user,
)
from tests.integration_helpers import (
    CONNECTIONS,
    create_project_row,
    fetch_audit,
    sign,
)

pytestmark = pytest.mark.integration

SECRET = "sk-live-Zx9Qw8Er7Ty6Ui5Op4As3Df2"
OTHER_KEY = "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVowMTIzNDU="  # 另一把 32 bytes 金鑰
SIG_ERROR = "內部服務簽章無效"


@dataclass
class Env:
    client: httpx.AsyncClient
    admin_headers: dict[str, str]
    database_url: str
    admin: AccountFixture
    project: uuid.UUID
    connection_id: str

    def headers(
        self,
        *,
        project: uuid.UUID | None = None,
        ts: int | None = None,
        secret: str = TEST_INTERNAL_SECRET,
        signed_project: uuid.UUID | None = None,
        drop: str | None = None,
    ) -> dict[str, str]:
        project = project or self.project
        stamp = ts if ts is not None else int(time.time())
        signature = sign(secret, stamp, self.connection_id, signed_project or project)
        headers = {
            "X-JB-Internal-Timestamp": str(stamp),
            "X-JB-Project-Id": str(project),
            "X-JB-Internal-Signature": signature,
        }
        if drop is not None:
            del headers[drop]
        return headers

    async def resolve(
        self, headers: dict[str, str], connection_id: str | None = None
    ) -> httpx.Response:
        return await self.client.post(
            f"{CONNECTIONS}/{connection_id or self.connection_id}/resolve", headers=headers
        )


async def _build(
    client: httpx.AsyncClient, database_url: str, *, status: str = "active", projects: bool = True
) -> Env:
    admin = await create_user(database_url, roles=(IT_ADMIN,))
    admin_headers = await token_for(client, admin)
    project = await create_project_row(database_url, admin)
    created = await client.post(
        CONNECTIONS,
        headers=admin_headers,
        json={
            "name": f"resolve-{uuid.uuid4().hex[:8]}",
            "type": "http",
            "config": {"base_url": "https://api.example.com", "auth_mode": "bearer"},
            "secret": SECRET,
            "allowed_project_ids": [str(project)] if projects else [],
            "status": status,
        },
    )
    assert created.status_code == 201, created.text
    return Env(client, admin_headers, database_url, admin, project, created.json()["data"]["id"])


@pytest.fixture
async def env(make_auth_client: ClientFactory, migrated_database: str) -> AsyncIterator[Env]:
    async with make_auth_client() as client:
        yield await _build(client, migrated_database)


async def _audit_actions(env: Env) -> list[str]:
    return [row.action for row in await fetch_audit(env.database_url, env.connection_id)]


async def test_valid_signature_returns_plaintext_and_audits(env: Env) -> None:
    response = await env.resolve(env.headers())
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    data = response.json()["data"]
    assert data["credentials"] == {"secret": SECRET}
    assert data["connection_id"] == env.connection_id
    assert data["type"] == "http"
    assert data["config"]["base_url"] == "https://api.example.com"

    rows = [r for r in await fetch_audit(env.database_url, env.connection_id)]
    resolved = [r for r in rows if r.action == "integration.credential_resolved"]
    assert len(resolved) == 1
    row = resolved[0]
    assert row.user_id is None
    assert row.details["project_id"] == str(env.project)
    assert row.details["connection_id"] == env.connection_id
    assert row.details["type"] == "http"
    assert SECRET not in json.dumps(row.details)


async def test_resolve_does_not_need_login_and_ignores_bearer(env: Env) -> None:
    only_bearer = await env.client.post(
        f"{CONNECTIONS}/{env.connection_id}/resolve", headers=env.admin_headers
    )
    assert only_bearer.status_code == 401
    assert only_bearer.json()["error"]["code"] == "INTERNAL_SIGNATURE_INVALID"
    # 有簽章時，帶著無效的 Bearer 也不影響（端點不看 Authorization）
    both = await env.resolve({**env.headers(), "Authorization": "Bearer nonsense"})
    assert both.status_code == 200


async def test_invalid_signatures_all_return_the_same_401(env: Env) -> None:
    other_project = await create_project_row(env.database_url, env.admin)
    good = env.headers()
    cases: dict[str, dict[str, str]] = {
        "tampered": {**good, "X-JB-Internal-Signature": "0" * 64},
        "uppercase": {**good, "X-JB-Internal-Signature": good["X-JB-Internal-Signature"].upper()},
        "wrong_secret": env.headers(secret="another-internal-secret-0123456789ab"),
        "stale": env.headers(ts=int(time.time()) - 301),
        "future": env.headers(ts=int(time.time()) + 301),
        "project_mismatch": env.headers(project=other_project, signed_project=env.project),
        "no_timestamp": env.headers(drop="X-JB-Internal-Timestamp"),
        "no_project": env.headers(drop="X-JB-Project-Id"),
        "no_signature": env.headers(drop="X-JB-Internal-Signature"),
        "bad_project": {**good, "X-JB-Project-Id": "not-a-uuid"},
        "bad_timestamp": {**good, "X-JB-Internal-Timestamp": "yesterday"},
    }
    bodies = set()
    for label, headers in cases.items():
        response = await env.resolve(headers)
        assert response.status_code == 401, label
        error = response.json()["error"]
        assert error["code"] == "INTERNAL_SIGNATURE_INVALID", label
        assert error["message"] == SIG_ERROR, label
        bodies.add(response.text)
    assert len(bodies) == 1  # 回應內容完全一致，不透露失敗在哪一步
    # 簽章驗證失敗不寫稽核
    assert await _audit_actions(env) == ["integration.connection_created"]


async def test_signature_is_bound_to_connection(env: Env) -> None:
    other = await env.client.post(
        CONNECTIONS,
        headers=env.admin_headers,
        json={
            "name": f"resolve-other-{uuid.uuid4().hex[:8]}",
            "type": "teams_webhook",
            "config": {},
            "secret": "https://x.webhook.office.com/abc",
            "allowed_project_ids": [str(env.project)],
        },
    )
    other_id = other.json()["data"]["id"]
    response = await env.resolve(env.headers(), connection_id=other_id)  # 拿 A 的簽章去讀 B
    assert response.status_code == 401


async def test_timestamp_within_skew_is_accepted(env: Env) -> None:
    response = await env.resolve(env.headers(ts=int(time.time()) - 290))
    assert response.status_code == 200


async def test_replayed_signature_is_rejected(env: Env) -> None:
    headers = env.headers()
    assert (await env.resolve(headers)).status_code == 200
    second = await env.resolve(headers)
    assert second.status_code == 401
    assert second.json()["error"]["code"] == "INTERNAL_SIGNATURE_INVALID"


async def test_failed_attempt_does_not_burn_a_valid_signature(env: Env) -> None:
    good = env.headers()
    await env.resolve({**good, "X-JB-Project-Id": str(uuid.uuid4())})
    assert (await env.resolve(good)).status_code == 200


async def test_project_not_in_allowlist_is_403_and_audited(env: Env) -> None:
    outsider = await create_project_row(env.database_url, env.admin)
    response = await env.resolve(env.headers(project=outsider))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "INTEGRATION_PROJECT_NOT_ALLOWED"
    assert "credentials" not in response.text
    denied = [
        r
        for r in await fetch_audit(env.database_url, env.connection_id)
        if r.action == "integration.credential_resolve_denied"
    ]
    assert len(denied) == 1
    assert denied[0].details["reason"] == "project_not_allowed"
    assert denied[0].details["project_id"] == str(outsider)
    assert denied[0].user_id is None


async def test_empty_allowlist_means_no_project_can_use_it(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    async with make_auth_client() as client:
        env = await _build(client, migrated_database, projects=False)
        response = await env.resolve(env.headers())
    assert response.status_code == 403


async def test_disabled_connection_is_409_and_audited(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    async with make_auth_client() as client:
        env = await _build(client, migrated_database, status="disabled")
        response = await env.resolve(env.headers())
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "INTEGRATION_DISABLED"
        rows = await fetch_audit(migrated_database, env.connection_id)
    denied = [r for r in rows if r.action == "integration.credential_resolve_denied"]
    assert [r.details["reason"] for r in denied] == ["disabled"]


async def test_missing_connection_is_404(env: Env) -> None:
    missing = str(uuid.uuid4())
    headers = {
        "X-JB-Internal-Timestamp": str(int(time.time())),
        "X-JB-Project-Id": str(env.project),
    }
    headers["X-JB-Internal-Signature"] = sign(
        TEST_INTERNAL_SECRET, headers["X-JB-Internal-Timestamp"], missing, env.project
    )
    response = await env.resolve(headers, connection_id=missing)
    assert response.status_code == 404


async def test_unset_internal_secret_is_503(
    make_auth_client: ClientFactory, migrated_database: str
) -> None:
    async with make_auth_client(internal_service_secret=None) as client:
        env = await _build(client, migrated_database)
        response = await env.resolve(env.headers())
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "INTERNAL_SERVICE_NOT_CONFIGURED"


async def test_unset_encryption_key_is_503_after_signature_check(
    make_auth_client: ClientFactory, migrated_database: str, env: Env
) -> None:
    async with make_auth_client(app_env="development", integrations_encryption_key=None) as client:
        bad = await client.post(
            f"{CONNECTIONS}/{env.connection_id}/resolve",
            headers={**env.headers(), "X-JB-Internal-Signature": "0" * 64},
        )
        good = await client.post(
            f"{CONNECTIONS}/{env.connection_id}/resolve", headers=env.headers()
        )
    assert bad.status_code == 401
    assert good.status_code == 503
    assert good.json()["error"]["code"] == "INTEGRATIONS_NOT_CONFIGURED"


async def test_wrong_encryption_key_is_503_key_mismatch(
    make_auth_client: ClientFactory, migrated_database: str, env: Env
) -> None:
    async with make_auth_client(integrations_encryption_key=OTHER_KEY) as client:
        response = await client.post(
            f"{CONNECTIONS}/{env.connection_id}/resolve", headers=env.headers()
        )
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "INTEGRATIONS_KEY_MISMATCH"
        assert SECRET not in response.text
        # 測試連線：失敗也是 200，訊息說明解不開
        admin_headers = await token_for(client, env.admin)
        tested: Any = await client.post(
            f"{CONNECTIONS}/{env.connection_id}/test", headers=admin_headers
        )
    assert tested.status_code == 200
    assert tested.json()["data"]["ok"] is False
    assert "無法解密" in tested.json()["data"]["message"]
