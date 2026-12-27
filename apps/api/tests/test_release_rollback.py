"""正式環境的回復與發布的安全邊界（P5-e2 #77；ADR-0008、ADR-0020）。

- 手動回復：預覽（dry-run、服務差異）、權限、原因必填、目標必須曾在正式環境成功過；成功後原本
  `deployed` 的申請 → `rolled_back`；通知 Project owner 與 IT Admin；平台事件與 SSE。
- 部署當下的自動回復：申請 `failed`、通知 Project owner 與 IT Admin。
- AI 不能發布：發布與回復端點只接受使用者 token；worker 任務只接受已核准的申請與使用者建立的回復。
- `POST /applications/{id}/publish` 回 410；列表與「待我核准」。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import create_async_engine

from app.models import Deployment
from app.services.remediation.registry import ACTIONS
from jb_one_worker.deploy_runtime import open_deploy_resources
from jb_one_worker.production import ProductionHealthStep
from jb_one_worker.production_release import execute_release, run_production_rollback
from tests.production_helpers import API, PROD_KEY, World, digest, world
from tests.release_helpers import ReleaseWorld, make_release_world
from tests.runtime_helpers import runtime_db

pytestmark = pytest.mark.integration

__all__ = ["runtime_db", "world"]


@pytest.fixture(autouse=True)
def _fast_health_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ProductionHealthStep, "retry_interval_seconds", 0.0)


@pytest.fixture
async def rw(world: World) -> AsyncIterator[ReleaseWorld]:
    yield await make_release_world(world)


def _rollback_url(rw: ReleaseWorld) -> str:
    return f"{API}/applications/{rw.app_id}/environments/production/rollback"


def _with_remark(rw: ReleaseWorld) -> dict[str, object]:
    dsl = rw.w_dsl()
    entity = next(e for e in dsl["entities"] if e["code"] == "work_request")
    entity["fields"].append({"code": "remark", "name": "備註", "type": "string"})
    return dsl


# ---- 手動回復 ----


async def test_manual_rollback_preview_permissions_and_result(rw: ReleaseWorld) -> None:
    v1 = await rw.tested_version()
    await rw.publish(v1)
    v2 = await rw.tested_version(dsl=_with_remark(rw))
    second = await rw.publish(v2)
    never = await rw.w.version()

    preview_url = f"{_rollback_url(rw)}-preview"
    # 權限：一般成員 403、非成員 404
    assert (await rw.member.get(preview_url, to=str(v1))).status_code == 403
    assert (await rw.outsider.get(preview_url, to=str(v1))).status_code == 404
    # 目標：目前的正式版本、從沒成功過 → 409；不屬於應用 → 422
    assert (await rw.owner.get(preview_url, to=str(v2))).status_code == 409
    never_resp = await rw.owner.get(preview_url, to=str(never))
    assert never_resp.status_code == 409 and "從來沒有" in never_resp.json()["error"]["message"]
    assert (await rw.owner.get(preview_url, to=str(uuid.uuid4()))).status_code == 422

    preview = await rw.owner.get(preview_url, to=str(v1))
    assert preview.status_code == 200, preview.text
    data = preview.json()["data"]
    assert data["from_version"]["version"] == 2 and data["to_version"]["version"] == 1
    assert data["blocked"] is False and data["schema_check"]["is_rollback"] is True
    assert any(item["field"] == "remark" for item in data["schema_check"]["retained"])
    assert data["services"] == []

    # 原因必填、權限
    assert (
        await rw.owner.post(_rollback_url(rw), {"to_version_id": str(v1), "reason": "  "})
    ).status_code == 422
    assert (
        await rw.member.post(_rollback_url(rw), {"to_version_id": str(v1), "reason": "錯誤率高"})
    ).status_code == 403
    with rw.w.worker():
        response = await rw.owner.post(
            _rollback_url(rw), {"to_version_id": str(v1), "reason": "新版報表錯誤"}
        )
    assert response.status_code == 202, response.text
    deployment = response.json()["data"]
    assert deployment["environment"] == "production" and deployment["triggered_by"] == "user"
    assert deployment["status"] == "succeeded" and deployment["rollback_reason"] == "新版報表錯誤"
    application, _ = await rw.w.load()
    assert application.current_version_id == v1

    # 原本 deployed 的申請 → rolled_back，稽核
    assert (await rw.row(second["id"])).status == "rolled_back"
    rolled = [a for a in await rw.release_audits(second["id"]) if a.action == "release.rolled_back"]
    assert rolled and rolled[0].user_id == rw.owner.id
    assert rolled[0].details["triggered_by"] == "user"
    [requested] = await rw.w.audits("application.production_rollback_requested")
    assert requested["reason"] == "新版報表錯誤"
    # 通知 Project owner 與 IT Admin；平台事件與 SSE
    for actor in (rw.owner, rw.it_admin, rw.it_admin2):
        titles = [
            n.title for n in await rw.notifications(actor) if n.resource_type == "application"
        ]
        assert any("手動回復完成" in t for t in titles), titles
    assert not [n for n in await rw.notifications(rw.member) if n.resource_type == "application"]
    [event] = await rw.outbox("deployment.rolled_back")
    assert event.actor_user_id == rw.owner.id
    assert (event.payload["from_version"], event.payload["to_version"]) == (2, 1)
    assert event.payload["release_request_ids"] == [second["id"]]
    assert event.payload["deployment"]["triggered_by"] == "user"
    [started] = await rw.w.events("rollback.started")
    [completed] = await rw.w.events("rollback.completed")
    assert started["deployment_id"] == completed["deployment_id"] == deployment["id"]
    assert completed["result"] == "succeeded"

    # 回復到 v2（已成功過）也可以；v1 的申請不受影響
    with rw.w.worker():
        back = await rw.owner.post(
            _rollback_url(rw), {"to_version_id": str(v2), "reason": "修好了"}
        )
    assert back.status_code == 202 and back.json()["data"]["status"] == "succeeded"


async def test_deploy_time_auto_rollback_notifies_owner_and_it_admin(rw: ReleaseWorld) -> None:
    await rw.w.set_secret(PROD_KEY, environment="production")
    v1 = await rw.tested_version(service_seed="good")
    first = (await rw.request(rw.owner, v1)).json()["data"]
    assert (await rw.approve(rw.it_admin, first["id"])).json()["data"]["status"] == "deployed"
    rw.w.containers.bad_digests.add(digest("bad"))
    v2 = await rw.tested_version(service_seed="bad")
    second = (await rw.request(rw.owner, v2)).json()["data"]
    data = (await rw.approve(rw.it_admin, second["id"])).json()["data"]
    assert data["status"] == "failed" and data["error_code"] == "SERVICE_HEALTH_CHECK_FAILED"
    assert data["deployment"]["app_version_id"] == str(v2)  # 指向失敗的那一筆
    application, deployments = await rw.w.load()
    assert application.current_version_id == v1
    auto = deployments[-1]
    assert auto.triggered_by == "auto_rollback" and auto.status == "succeeded"
    assert auto.release_request_id == uuid.UUID(second["id"])
    # 第一筆申請仍是 deployed（自動回復是回到它，不是回復它）
    assert (await rw.row(first["id"])).status == "deployed"
    for actor in (rw.owner, rw.it_admin):
        titles = [
            n.title for n in await rw.notifications(actor) if n.resource_type == "application"
        ]
        assert any("部署當下自動回復完成" in t for t in titles), titles
    [event] = await rw.outbox("deployment.rolled_back")
    assert event.actor_user_id is None
    assert event.payload["deployment"]["triggered_by"] == "auto_rollback"
    assert event.payload["release_request_ids"] == []
    [completed] = await rw.w.events("rollback.completed")
    assert completed["triggered_by"] == "auto_rollback"


# ---- AI 不能發布 ----


async def test_release_endpoints_only_accept_user_tokens(rw: ReleaseWorld) -> None:
    v1 = await rw.tested_version()
    release_id = (await rw.request(rw.member, v1)).json()["data"]["id"]
    client = rw.owner.client
    internal = {"Authorization": "Bearer not-a-user-token", "X-JB-One-Signature": "v1=forged"}
    for method, path in (
        ("POST", rw.releases_url),
        ("POST", f"{API}/releases/{release_id}/approve"),
        ("POST", f"{API}/releases/{release_id}/reject"),
        ("POST", f"{API}/releases/{release_id}/cancel"),
        ("POST", _rollback_url(rw)),
    ):
        for headers in ({}, internal):
            response = await client.request(method, path, headers=headers, json={})
            assert response.status_code == 401, (method, path, response.text)
    assert (await rw.row(release_id)).status == "pending"

    # OpenAPI：每個發布與回復端點都要求使用者的 Bearer token
    schema = rw.w.app.openapi()
    release_paths = [
        path for path in schema["paths"] if "/releases" in path or "environments/production" in path
    ]
    assert len(release_paths) >= 6
    for path in release_paths:
        for method, operation in schema["paths"][path].items():
            assert operation.get("security") == [{"HTTPBearer": []}], (method, path)


def test_maintenance_agent_whitelist_cannot_publish_or_roll_back() -> None:
    """A12 的白名單修復動作（唯一會自動動手的 Agent）沒有任何發布、核准或正式回復的動作。

    P7-h #60 的 `restore_test_environment` 只部署回**測試環境**曾成功的版本（ADR-0008 允許 AI
    自主部署測試環境），`restart_code_service` 只重啟既有 container、不換版本。
    """
    for code in ACTIONS:
        assert not any(
            word in code for word in ("publish", "approve", "rollback", "production", "deploy")
        ), code
    restore = ACTIONS["restore_test_environment"]
    assert restore.target_type == "test_environment"


async def test_worker_tasks_only_run_approved_releases_and_user_rollbacks(
    rw: ReleaseWorld,
) -> None:
    v1 = await rw.tested_version()
    pending = (await rw.request(rw.member, v1)).json()["data"]
    with rw.w.worker():
        async with open_deploy_resources() as resources:
            assert await execute_release(resources, uuid.UUID(pending["id"])) == "skipped"
            assert await execute_release(resources, uuid.uuid4()) == "skipped"
    _, deployments = await rw.w.load()
    assert [d for d in deployments if d.environment == "production"] == []

    # 回復任務只接受使用者建立的 queued 回復部署（不是 auto_rollback／maintenance）
    engine = create_async_engine(rw.url)
    try:
        async with engine.begin() as conn:
            deployment_id = (
                await conn.execute(
                    insert(Deployment)
                    .values(
                        application_id=rw.app_id,
                        app_version_id=v1,
                        environment="production",
                        status="queued",
                        triggered_by="maintenance",
                        rollback_from=v1,
                    )
                    .returning(Deployment.id)
                )
            ).scalar_one()
    finally:
        await engine.dispose()
    with rw.w.worker():
        assert await run_production_rollback(deployment_id) == "skipped"
        assert await run_production_rollback(uuid.uuid4()) == "skipped"


# ---- 舊端點與列表 ----


async def test_publish_endpoint_is_gone(rw: ReleaseWorld) -> None:
    response = await rw.owner.post(f"{API}/applications/{rw.app_id}/publish", {})
    assert response.status_code == 410
    error = response.json()["error"]
    assert error["code"] == "PUBLISH_ENDPOINT_REMOVED" and "releases" in error["message"]
    assert (await rw.outsider.post(f"{API}/applications/{rw.app_id}/publish", {})).status_code == (
        404
    )


async def test_lists_and_awaiting_me(rw: ReleaseWorld) -> None:
    v1 = await rw.tested_version()
    deployed = await rw.publish(v1)
    v2 = await rw.tested_version()
    pending = (await rw.request(rw.member, v2)).json()["data"]

    async def ids(actor_get: object, **params: str) -> list[str]:
        # 資料庫在測試之間共用：IT Admin 看得到別的測試留下的申請，一律限定這個應用
        response = await actor_get(  # type: ignore[operator]
            f"{API}/releases", application_id=str(rw.app_id), **params
        )
        assert response.status_code == 200, response.text
        return [item["id"] for item in response.json()["data"]]

    assert await ids(rw.owner.get) == [pending["id"], deployed["id"]]
    assert await ids(rw.owner.get, awaiting_me="true") == [pending["id"]]
    assert await ids(rw.member.get, awaiting_me="true") == []  # 申請者不能核准自己的
    assert await ids(rw.it_admin.get, awaiting_me="true") == []  # dsl_only 不需要 IT Admin
    assert await ids(rw.owner.get, status="deployed") == [deployed["id"]]
    app_list = await rw.member.get(rw.releases_url, page_size="1")
    assert [r["id"] for r in app_list.json()["data"]] == [pending["id"]]
    assert app_list.json()["meta"]["total"] == 2
    detail = (await rw.detail(rw.member, pending["id"])).json()["data"]
    assert detail["compare"]["from_version_id"] == str(v1)
    assert detail["compare"]["to_version_id"] == str(v2)
    assert detail["compare"]["api_path"].endswith(f"from={v1}&to={v2}")
    # 部署紀錄可以只列正式環境（發布分頁用）
    production = await rw.member.get(
        f"{API}/applications/{rw.app_id}/deployments", environment="production"
    )
    assert {d["environment"] for d in production.json()["data"]} == {"production"}
    assert production.json()["meta"]["total"] == 1
    # IT Admin 的待我核准：owner_approved 的 code／destructive
    await rw.reject(rw.owner, pending["id"], "改天")
    await rw.w.set_secret(PROD_KEY, environment="production")
    v3 = await rw.tested_version(service_seed="svc")
    code = (await rw.request(rw.owner, v3)).json()["data"]
    assert await ids(rw.it_admin.get, awaiting_me="true") == [code["id"]]
    assert await ids(rw.owner.get, awaiting_me="true") == []
