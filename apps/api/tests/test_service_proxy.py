"""程式碼服務代理（P4-b #49）：`/api/v1/apps/{app_code}/svc/{service}/{path}`。

服務一律用 `httpx.MockTransport` 假裝（透過 `app.state.service_proxy_transport` 注入），
並驗證平台送出的請求：URL、query、body、簽章（用應用專屬衍生金鑰驗）、被移除的 header。
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import insert, update
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.permissions import GENERAL_USER, IT_ADMIN, PROJECT_OWNER
from app.models import Application, AppVersion, Deployment, Project
from jb_one_codegen import derive_app_signing_key
from jb_one_codegen.signing import SignatureError, verify_headers
from tests.application_helpers import dsl_for
from tests.conftest import ClientFactory, create_user
from tests.project_helpers import Actor, add_member, make_project, sign_in

pytestmark = pytest.mark.integration

PLATFORM_SECRET = "platform-signing-secret-0123456789abcdef"
BASE_URL = "http://report-api.test:8000"
PLAN = {"services": {"report_api": {"kind": "api", "base_url": BASE_URL}}}

Handler = Callable[[httpx.Request], httpx.Response]


@dataclass
class FakeService:
    """記錄收到的請求，回應內容可以在測試裡換。"""

    seen: list[httpx.Request] = field(default_factory=list)
    bodies: list[bytes] = field(default_factory=list)
    respond: Handler = lambda request: httpx.Response(
        200, json={"success": True, "data": {"ok": True}}
    )

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        self.bodies.append(request.read())
        return self.respond(request)

    def configure(self, app: FastAPI) -> None:
        app.state.service_proxy_transport = httpx.MockTransport(self.handler)


async def run_sql(database_url: str, statement: Any) -> Any:
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            return await conn.execute(statement)
    finally:
        await engine.dispose()


async def application_of(actor: Actor, project: dict[str, Any]) -> dict[str, Any]:
    response = await actor.get(f"/api/v1/projects/{project['id']}/application")
    assert response.status_code == 200, response.text
    data: dict[str, Any] = response.json()["data"]
    return data


async def deploy(
    database_url: str,
    application_id: str,
    created_by: uuid.UUID,
    *,
    plan: Any = None,
    status: str = "succeeded",
    completed_at: datetime | None = None,
    version_id: uuid.UUID | None = None,
    set_as_test_version: bool = True,
    version_number: int = 1,
) -> uuid.UUID:
    """建立一個版本與一筆部署；預設把它設成應用目前的測試版本。回傳 version id。"""
    app_id = uuid.UUID(application_id)
    if version_id is None:
        version_id = (
            await run_sql(
                database_url,
                insert(AppVersion)
                .values(
                    application_id=app_id,
                    version=version_number,
                    dsl={"dsl_version": "1.0"},
                    dsl_version="1.0",
                    created_by=created_by,
                )
                .returning(AppVersion.id),
            )
        ).scalar_one()
    await run_sql(
        database_url,
        insert(Deployment).values(
            application_id=app_id,
            app_version_id=version_id,
            environment="test",
            status=status,
            triggered_by="user",
            plan=PLAN if plan is None else plan,
            deployed_by=created_by,
            completed_at=completed_at or datetime.now(UTC),
        ),
    )
    if set_as_test_version:
        await run_sql(
            database_url,
            update(Application).where(Application.id == app_id).values(test_version_id=version_id),
        )
    return uuid.UUID(str(version_id))


@dataclass
class Setup:
    owner: Actor
    project: dict[str, Any]
    application: dict[str, Any]

    @property
    def app_code(self) -> str:
        code: str = self.application["code"]
        return code

    def url(self, path: str = "items", service: str = "report_api") -> str:
        return f"/api/v1/apps/{self.app_code}/svc/{service}/{path}"


async def setup(client: httpx.AsyncClient, db: str, *, deploy_plan: bool = True) -> Setup:
    account = await create_user(db, roles=(PROJECT_OWNER,))
    owner = await sign_in(client, account)
    project = await make_project(owner, "代理測試")
    application = await application_of(owner, project)
    if deploy_plan:
        await deploy(db, application["id"], account.id)
    return Setup(owner, project, application)


def call(
    actor: Actor, method: str, url: str, **kwargs: Any
) -> Any:  # 回傳 coroutine，讓測試可以覆寫 header
    headers = {**actor.headers, **kwargs.pop("headers", {})}
    return actor.client.request(method, url, headers=headers, **kwargs)


def derived_key(app_code: str) -> str:
    return derive_app_signing_key(PLATFORM_SECRET, app_code)


# ---- 轉送內容 ----


async def test_member_get_with_query_is_forwarded_and_signed(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    fake = FakeService()
    async with make_auth_client(
        configure=fake.configure, service_signing_secret=PLATFORM_SECRET
    ) as client:
        s = await setup(client, migrated_database)
        response = await call(
            s.owner,
            "GET",
            s.url("reports/2026 q1?x=1") + "&tag=a&tag=b&name=%E5%A0%B1",
            headers={
                "Cookie": "refresh_token=secret",
                "X-JB-One-User-Id": "99999999-9999-9999-9999-999999999999",
                "X-JB-One-Signature": "v1=forged",
                "X-Custom": "hello",
            },
        )

    assert response.status_code == 200, response.text
    assert response.json() == {"success": True, "data": {"ok": True}}
    [request] = fake.seen
    assert request.method == "GET"
    assert request.url.host == "report-api.test"
    assert request.url.port == 8000
    assert request.url.raw_path.split(b"?")[0] == b"/reports/2026%20q1"
    assert request.url.query == b"x=1&tag=a&tag=b&name=%E5%A0%B1"
    assert "authorization" not in request.headers
    assert "cookie" not in request.headers
    assert request.headers["x-custom"] == "hello"
    assert request.headers["x-request-id"]
    identity = verify_headers(
        request.headers, derived_key(s.app_code), app_code=s.app_code, service="report_api"
    )
    assert identity.user_id == str(s.owner.id)
    assert identity.department_id
    assert request.headers["x-jb-one-user-id"] == str(s.owner.id)


async def test_member_post_body_is_forwarded_unchanged(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    fake = FakeService()
    fake.respond = lambda request: httpx.Response(201, json={"created": True})
    async with make_auth_client(
        configure=fake.configure, service_signing_secret=PLATFORM_SECRET
    ) as client:
        s = await setup(client, migrated_database)
        response = await call(s.owner, "POST", s.url("items"), json={"name": "報表", "qty": 3})
        empty = await call(s.owner, "DELETE", s.url("items/7"))

    assert response.status_code == 201
    assert response.json() == {"created": True}
    assert fake.seen[0].method == "POST"
    assert fake.seen[0].headers["content-type"] == "application/json"
    assert fake.bodies[0] == '{"name":"報表","qty":3}'.encode()
    assert empty.status_code == 201
    assert fake.seen[1].method == "DELETE"
    assert fake.bodies[1] == b""


async def test_upstream_status_body_and_headers_pass_through_except_cookies(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    fake = FakeService()
    fake.respond = lambda request: httpx.Response(
        404,
        content=b'{"error":"no such item"}',
        headers=[
            ("Content-Type", "application/json"),
            ("Set-Cookie", "session=abc"),
            ("Set-Cookie", "other=def"),
            ("X-Custom", "one"),
            ("X-Custom", "two"),
            ("Access-Control-Allow-Origin", "*"),
        ],
    )
    async with make_auth_client(
        configure=fake.configure, service_signing_secret=PLATFORM_SECRET
    ) as client:
        s = await setup(client, migrated_database)
        response = await call(s.owner, "GET", s.url("items/9"))

    assert response.status_code == 404
    assert response.content == b'{"error":"no such item"}'
    assert response.headers["content-type"] == "application/json"
    assert response.headers.get_list("x-custom") == ["one", "two"]
    assert "set-cookie" not in response.headers
    assert "access-control-allow-origin" not in response.headers
    assert response.headers["x-request-id"]


async def test_path_traversal_is_rejected_and_odd_characters_are_encoded(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    fake = FakeService()
    async with make_auth_client(
        configure=fake.configure, service_signing_secret=PLATFORM_SECRET
    ) as client:
        s = await setup(client, migrated_database)
        dotdot = await call(s.owner, "GET", s.url("a/%2e%2e/b"))
        encoded = await call(s.owner, "GET", s.url("a%3Fb%23c"))

    assert dotdot.status_code == 404
    assert encoded.status_code == 200
    [request] = fake.seen
    assert request.url.raw_path == b"/a%3Fb%23c"


async def test_the_latest_succeeded_deployment_of_the_test_version_is_used(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    fake = FakeService()
    old = {"services": {"report_api": {"kind": "api", "base_url": "http://old.test:8000"}}}
    newer = {"services": {"report_api": {"kind": "api", "base_url": "http://new.test:8000"}}}
    failed = {"services": {"report_api": {"kind": "api", "base_url": "http://failed.test:8000"}}}
    other_version = {"services": {"report_api": {"kind": "api", "base_url": "http://v2.test:8000"}}}
    now = datetime.now(UTC)
    async with make_auth_client(
        configure=fake.configure, service_signing_secret=PLATFORM_SECRET
    ) as client:
        s = await setup(client, migrated_database, deploy_plan=False)
        db, app_id, uid = migrated_database, s.application["id"], s.owner.id
        version = await deploy(db, app_id, uid, plan=old, completed_at=now - timedelta(hours=2))
        await deploy(db, app_id, uid, plan=newer, version_id=version, completed_at=now)
        await deploy(
            db,
            app_id,
            uid,
            plan=failed,
            version_id=version,
            status="failed",
            completed_at=now + timedelta(hours=1),
            set_as_test_version=False,
        )
        await deploy(
            db,
            app_id,
            uid,
            plan=other_version,
            set_as_test_version=False,
            version_number=2,
            completed_at=now + timedelta(hours=2),
        )
        response = await call(s.owner, "GET", s.url())

    assert response.status_code == 200
    assert [r.url.host for r in fake.seen] == ["new.test"]


# ---- 權限 ----


async def test_non_member_who_can_see_the_project_gets_403_and_hidden_project_gets_404(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    fake = FakeService()
    async with make_auth_client(
        configure=fake.configure, service_signing_secret=PLATFORM_SECRET
    ) as client:
        s = await setup(client, migrated_database)
        it_admin = await sign_in(client, await create_user(migrated_database, roles=(IT_ADMIN,)))
        stranger = await sign_in(
            client, await create_user(migrated_database, roles=(GENERAL_USER,))
        )
        member_account = await create_user(migrated_database, roles=(GENERAL_USER,))
        member = await sign_in(client, member_account)
        added = await add_member(s.owner, s.project["id"], member_account)
        by_admin = await call(it_admin, "GET", s.url())
        by_stranger = await call(stranger, "GET", s.url())
        by_member = await call(member, "GET", s.url())

    assert added.status_code == 201, added.text
    assert by_admin.status_code == 403
    assert by_admin.json()["error"]["code"] == "FORBIDDEN"
    assert by_stranger.status_code == 404
    assert by_member.status_code == 200
    assert len(fake.seen) == 1


async def test_unknown_application_is_404_and_missing_token_is_401(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    fake = FakeService()
    async with make_auth_client(
        configure=fake.configure, service_signing_secret=PLATFORM_SECRET
    ) as client:
        s = await setup(client, migrated_database)
        unknown = await call(s.owner, "GET", "/api/v1/apps/no_such_app_zzzz/svc/report_api/x")
        anonymous = await client.get(s.url())
        garbage = await client.get(s.url(), headers={"Authorization": "Bearer not-a-token"})

    assert unknown.status_code == 404
    assert anonymous.status_code == 401
    assert garbage.status_code == 401
    assert fake.seen == []


async def test_archived_project_is_404(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    fake = FakeService()
    async with make_auth_client(
        configure=fake.configure, service_signing_secret=PLATFORM_SECRET
    ) as client:
        s = await setup(client, migrated_database)
        await run_sql(
            migrated_database,
            update(Project)
            .where(Project.id == uuid.UUID(s.project["id"]))
            .values(status="archived"),
        )
        response = await call(s.owner, "GET", s.url())

    assert response.status_code == 404
    assert fake.seen == []


# ---- 部署狀態 ----


async def test_no_test_version_or_no_succeeded_deployment_is_503(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    fake = FakeService()
    async with make_auth_client(
        configure=fake.configure, service_signing_secret=PLATFORM_SECRET
    ) as client:
        s = await setup(client, migrated_database, deploy_plan=False)
        never = await call(s.owner, "GET", s.url())
        await deploy(migrated_database, s.application["id"], s.owner.id, status="failed", plan=PLAN)
        only_failed = await call(s.owner, "GET", s.url())

    for response in (never, only_failed):
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "SERVICE_NOT_DEPLOYED"
    assert fake.seen == []


@pytest.mark.parametrize(
    "plan",
    [
        {},
        {"services": {}},
        {"services": {"other_api": {"kind": "api", "base_url": BASE_URL}}},
        {"services": {"report_api": "http://report-api.test"}},
        {"services": {"report_api": {"kind": "api"}}},
        {"services": {"report_api": {"base_url": "ftp://report-api.test"}}},
        {"services": {"report_api": {"base_url": "http://user:pw@report-api.test"}}},
        {"services": {"report_api": {"base_url": "http://"}}},
        {"services": {"report_api": {"base_url": "http://report-api.test:99999"}}},
        {"services": {"report_api": {"base_url": 5}}},
        {"services": ["report_api"]},
        [],
    ],
)
async def test_service_missing_or_malformed_in_plan_is_503(
    migrated_database: str, make_auth_client: ClientFactory, plan: Any
) -> None:
    fake = FakeService()
    async with make_auth_client(
        configure=fake.configure, service_signing_secret=PLATFORM_SECRET
    ) as client:
        s = await setup(client, migrated_database, deploy_plan=False)
        await deploy(migrated_database, s.application["id"], s.owner.id, plan=plan)
        response = await call(s.owner, "GET", s.url())

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SERVICE_NOT_DEPLOYED"
    assert fake.seen == []


async def test_malformed_service_name_is_404(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    fake = FakeService()
    async with make_auth_client(
        configure=fake.configure, service_signing_secret=PLATFORM_SECRET
    ) as client:
        s = await setup(client, migrated_database)
        response = await call(s.owner, "GET", s.url(service="Report-API"))

    assert response.status_code == 404
    assert fake.seen == []


# ---- 上游失敗 ----


async def test_unreachable_and_timeout_and_rejected_signature_are_mapped(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    fake = FakeService()
    async with make_auth_client(
        configure=fake.configure, service_signing_secret=PLATFORM_SECRET
    ) as client:
        s = await setup(client, migrated_database)

        def refuse(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        def slow(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("slow", request=request)

        fake.respond = refuse
        unreachable = await call(s.owner, "GET", s.url())
        fake.respond = slow
        timeout = await call(s.owner, "GET", s.url())
        fake.respond = lambda request: httpx.Response(
            401, json={"success": False, "error": {"code": "INVALID_SIGNATURE"}}
        )
        rejected = await call(s.owner, "GET", s.url())

    assert unreachable.status_code == 502
    assert unreachable.json()["error"]["code"] == "SERVICE_UNREACHABLE"
    assert timeout.status_code == 504
    assert timeout.json()["error"]["code"] == "SERVICE_TIMEOUT"
    assert rejected.status_code == 502
    assert rejected.json()["error"]["code"] == "SERVICE_SIGNATURE_REJECTED"
    assert "INVALID_SIGNATURE" not in rejected.text


async def test_oversized_body_is_413_before_reaching_the_service(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    fake = FakeService()
    async with make_auth_client(
        configure=fake.configure,
        service_signing_secret=PLATFORM_SECRET,
        service_proxy_max_body_bytes=100,
    ) as client:
        s = await setup(client, migrated_database)
        declared = await call(s.owner, "POST", s.url(), content=b"x" * 101)

        async def chunks() -> Any:
            for _ in range(3):
                yield b"y" * 60

        streamed = await call(s.owner, "POST", s.url(), content=chunks())
        fits = await call(s.owner, "POST", s.url(), content=b"z" * 100)

    assert declared.status_code == 413
    assert declared.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"
    assert streamed.status_code == 413
    assert fits.status_code == 200
    assert len(fake.seen) == 1


async def test_logs_never_contain_signature_or_authorization(
    migrated_database: str, make_auth_client: ClientFactory, capfd: pytest.CaptureFixture[str]
) -> None:
    fake = FakeService()
    async with make_auth_client(
        configure=fake.configure, service_signing_secret=PLATFORM_SECRET
    ) as client:
        s = await setup(client, migrated_database)
        response = await call(s.owner, "GET", s.url())
    out = capfd.readouterr().out

    assert response.status_code == 200
    assert "service_proxy" in out
    assert derived_key(s.app_code) not in out
    assert PLATFORM_SECRET not in out
    assert "v1=" not in out
    assert s.owner.headers["Authorization"].split()[-1] not in out


# ---- 環境（P5-e2 #77）：/prod/svc 轉正式容器、/test/svc 與舊路徑轉測試容器 ----

PROD_BASE_URL = "http://jb-one-svc-prod-1a2b3c.test:8000"


async def _publish(db: str, s: Setup, *, default_role: bool = True) -> uuid.UUID:
    """把一個（有效 DSL 的）版本設成正式版本，並補一筆成功的正式部署（plan 指向正式容器）。"""
    dsl = dsl_for(s.app_code)
    if not default_role:
        for role in dsl["roles"]:
            role["default"] = False
    app_id = uuid.UUID(s.application["id"])
    version_id = (
        await run_sql(
            db,
            insert(AppVersion)
            .values(
                application_id=app_id, version=2, dsl=dsl, dsl_version="1.0", created_by=s.owner.id
            )
            .returning(AppVersion.id),
        )
    ).scalar_one()
    await run_sql(
        db,
        insert(Deployment).values(
            application_id=app_id,
            app_version_id=version_id,
            environment="production",
            status="succeeded",
            triggered_by="release",
            plan={"services": {"report_api": {"kind": "api", "base_url": PROD_BASE_URL}}},
            completed_at=datetime.now(UTC),
        ),
    )
    await run_sql(
        db,
        update(Application)
        .where(Application.id == app_id)
        .values(current_version_id=version_id, status="published"),
    )
    return uuid.UUID(str(version_id))


async def test_environment_routes_reach_their_own_containers_and_keys(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    fake = FakeService()
    async with make_auth_client(
        configure=fake.configure, service_signing_secret=PLATFORM_SECRET
    ) as client:
        s = await setup(client, migrated_database)
        # 還沒發布：正式環境 503
        not_yet = await call(s.owner, "GET", f"/api/v1/apps/{s.app_code}/prod/svc/report_api/x")
        await _publish(migrated_database, s)
        # 不是 Project 成員、只有 DSL 預設角色的使用者：正式環境可以、測試環境不行
        user = await sign_in(client, await create_user(migrated_database, roles=(GENERAL_USER,)))
        prod = await call(user, "GET", f"/api/v1/apps/{s.app_code}/prod/svc/report_api/items")
        test_denied = await call(user, "GET", f"/api/v1/apps/{s.app_code}/test/svc/report_api/x")
        test = await call(s.owner, "GET", f"/api/v1/apps/{s.app_code}/test/svc/report_api/items")
        legacy = await call(s.owner, "GET", s.url("items"))

    assert not_yet.status_code == 503
    assert not_yet.json()["error"]["code"] == "SERVICE_NOT_DEPLOYED"
    assert "正式環境" in not_yet.json()["error"]["message"]
    assert prod.status_code == 200, prod.text
    assert test_denied.status_code == 404  # 看不到 Project（測試環境只給成員）
    assert test.status_code == 200 and legacy.status_code == 200
    prod_request, test_request, legacy_request = fake.seen
    assert prod_request.url.host == "jb-one-svc-prod-1a2b3c.test"
    assert test_request.url.host == legacy_request.url.host == "report-api.test"
    # 正式環境的簽章用正式環境的衍生金鑰
    prod_key = derive_app_signing_key(PLATFORM_SECRET, s.app_code, "production")
    identity = verify_headers(
        prod_request.headers, prod_key, app_code=s.app_code, service="report_api"
    )
    assert identity.user_id == str(user.id)
    with pytest.raises(SignatureError):  # 測試環境的金鑰驗不過
        verify_headers(
            prod_request.headers, derived_key(s.app_code), app_code=s.app_code, service="report_api"
        )
    verify_headers(
        test_request.headers, derived_key(s.app_code), app_code=s.app_code, service="report_api"
    )


async def test_production_needs_an_app_role_and_hides_archived_projects(
    migrated_database: str, make_auth_client: ClientFactory
) -> None:
    fake = FakeService()
    async with make_auth_client(
        configure=fake.configure, service_signing_secret=PLATFORM_SECRET
    ) as client:
        s = await setup(client, migrated_database)
        await _publish(migrated_database, s, default_role=False)
        user = await sign_in(client, await create_user(migrated_database, roles=(GENERAL_USER,)))
        denied = await call(user, "GET", f"/api/v1/apps/{s.app_code}/prod/svc/report_api/x")
        unknown = await call(user, "GET", "/api/v1/apps/no_such_app/prod/svc/report_api/x")
        await run_sql(
            migrated_database,
            update(Project)
            .where(Project.id == uuid.UUID(s.project["id"]))
            .values(status="archived"),
        )
        archived = await call(s.owner, "GET", f"/api/v1/apps/{s.app_code}/prod/svc/report_api/x")

    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "APP_ACCESS_DENIED"
    assert unknown.status_code == 404 and archived.status_code == 404
    assert fake.seen == []
