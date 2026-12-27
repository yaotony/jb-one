"""發布閘門（P5-e2 #77）：每一項不通過都回 409 並列出原因；最後核准時再檢查；
正式版本在申請後被改變時 worker 以 `RELEASE_BASE_CHANGED` 失敗；部署失敗時申請轉 failed。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from jb_one_worker.production import ProductionHealthStep
from tests.production_helpers import PROD_KEY, TEST_KEY, World, digest, world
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


def _failed(response: httpx.Response) -> tuple[str, dict[str, dict[str, Any]]]:
    assert response.status_code == 409, response.text
    error = response.json()["error"]
    return error["code"], {item["key"]: item for item in error["details"]}


async def _preview(rw: ReleaseWorld, version_id: uuid.UUID) -> dict[str, Any]:
    response = await rw.member.get(f"{rw.releases_url}/preview", version_id=str(version_id))
    assert response.status_code == 200, response.text
    data: dict[str, Any] = response.json()["data"]
    return data


async def test_version_must_be_the_tested_test_version(rw: ReleaseWorld) -> None:
    untested = await rw.w.version()
    await rw.set_version(untested, qa_status="passed")  # 只看測試環境這一項
    code, failures = _failed(await rw.request(rw.member, untested))
    assert code == "RELEASE_GATE_FAILED" and set(failures) == {"test_version"}
    assert "測試環境" in failures["test_version"]["message"]

    v2 = await rw.tested_version()
    await rw.mark_tested(v2, status="failed")  # 最近一次測試部署失敗
    _, failures = _failed(await rw.request(rw.member, v2))
    assert set(failures) == {"test_version"}
    preview = await _preview(rw, v2)
    assert preview["gates_passed"] is False and preview["can_request"] is False
    assert {g["key"]: g["passed"] for g in preview["gates"]}["test_version"] is False


async def test_scan_qa_and_archived_project(rw: ReleaseWorld) -> None:
    v1 = await rw.tested_version()
    await rw.w.set_secret(TEST_KEY, environment="test")
    await rw.set_version(v1, scan_status="failed")
    code, failures = _failed(await rw.request(rw.member, v1))
    assert code == "RELEASE_GATE_FAILED" and set(failures) == {"scan"}
    await rw.set_version(v1, scan_status="not_run")
    assert set(_failed(await rw.request(rw.member, v1))[1]) == {"scan"}
    await rw.set_version(v1, scan_status="not_applicable")

    # RELEASE_REQUIRE_QA_PASSED：開（P5-b1 #75 起預設）時 qa_status 要 passed；關時不看 QA
    settings = rw.w.app.state.settings
    assert settings.release_require_qa_passed is True
    for status in ("not_run", "running", "failed"):
        await rw.set_version(v1, qa_status=status)
        code, failures = _failed(await rw.request(rw.member, v1))
        assert code == "RELEASE_GATE_FAILED" and set(failures) == {"qa"}, status
    await rw.set_version(v1, qa_status="passed")
    assert (await _preview(rw, v1))["gates_passed"] is True
    await rw.set_version(v1, qa_status="not_run")
    settings.release_require_qa_passed = False
    try:
        gates = {g["key"]: g for g in (await _preview(rw, v1))["gates"]}
        assert (
            gates["qa"]["passed"] is True
            and "RELEASE_REQUIRE_QA_PASSED=false" in gates["qa"]["message"]
        )
    finally:
        settings.release_require_qa_passed = True
    await rw.set_version(v1, qa_status="passed")

    # 專案封存
    await rw.set_project(status="archived")
    _, failures = _failed(await rw.request(rw.member, v1))
    assert set(failures) == {"project_active"}
    # 多項同時不通過：RELEASE_GATE_FAILED，details 全列
    await rw.set_version(v1, scan_status="failed")
    code, failures = _failed(await rw.request(rw.member, v1))
    assert code == "RELEASE_GATE_FAILED" and set(failures) == {"project_active", "scan"}


async def test_service_migrations_and_production_secrets(rw: ReleaseWorld) -> None:
    await rw.w.set_secret(TEST_KEY, environment="test")
    # 正式環境憑證沒設定：SECRETS_NOT_CONFIGURED，只列名稱不列值
    v1 = await rw.tested_version(service_seed="svc")
    code, failures = _failed(await rw.request(rw.member, v1))
    assert code == "SECRETS_NOT_CONFIGURED"
    assert failures["secrets"]["fields"] == ["HR_API_KEY"]
    assert TEST_KEY not in str(failures)

    await rw.w.set_secret(PROD_KEY, environment="production")
    # 自帶 migration 的服務：SERVICE_MIGRATION_UNSUPPORTED（與 P5-e1 相同的判斷）
    v2 = await rw.tested_version(service_seed="mig", migrations=True)
    code, failures = _failed(await rw.request(rw.member, v2))
    assert code == "SERVICE_MIGRATION_UNSUPPORTED"
    assert failures["service_migrations"]["fields"] == ["report_api"]
    legacy = await rw.tested_version(service_seed="legacy", migrations=None)
    assert _failed(await rw.request(rw.member, legacy))[0] == "SERVICE_MIGRATION_UNSUPPORTED"


async def test_gates_are_checked_again_at_final_approval(rw: ReleaseWorld) -> None:
    v1 = await rw.tested_version()
    release = (await rw.request(rw.member, v1)).json()["data"]
    await rw.set_version(v1, scan_status="failed")
    response = await rw.approve(rw.owner, release["id"])
    code, failures = _failed(response)
    assert code == "RELEASE_GATE_FAILED" and set(failures) == {"scan"}
    row = await rw.row(release["id"])
    assert row.status == "pending" and await rw.approvals(release["id"]) == []
    await rw.set_version(v1, scan_status="not_applicable")
    assert (await rw.approve(rw.owner, release["id"])).json()["data"]["status"] == "deployed"
    # 已經是正式版本就不能再發布
    v1_again = await rw.request(rw.member, v1)
    assert set(_failed(v1_again)[1]) == {"not_in_production"}


async def test_base_version_changed_after_request_fails_the_release(rw: ReleaseWorld) -> None:
    v1 = await rw.tested_version()
    await rw.publish(v1)
    other = await rw.w.version()
    v3 = await rw.tested_version()
    release = (await rw.request(rw.member, v3)).json()["data"]
    assert release["base_version"]["version"] == 1
    # 申請之後正式版本被改變（另一次發布或回復）
    await rw.set_application(current_version_id=other)
    response = await rw.approve(rw.owner, release["id"])
    data = response.json()["data"]
    assert data["status"] == "failed" and data["error_code"] == "RELEASE_BASE_CHANGED"
    assert data["deployment_id"] is None
    application, deployments = await rw.w.load()
    assert application.current_version_id == other
    assert len([d for d in deployments if d.environment == "production"]) == 1
    [failed_event] = await rw.outbox("release.failed")
    assert failed_event.payload["release"]["error_code"] == "RELEASE_BASE_CHANGED"
    assert "release.failed" in [a.action for a in await rw.release_audits(release["id"])]
    titles = [n.title for n in await rw.notifications(rw.member) if n.resource_id == release["id"]]
    assert any("發布失敗" in t for t in titles)


async def test_failed_deployment_marks_the_release_failed(rw: ReleaseWorld) -> None:
    await rw.w.set_secret(PROD_KEY, environment="production")
    rw.w.containers.bad_digests.add(digest("broken"))
    v1 = await rw.tested_version(service_seed="broken")
    release = (await rw.request(rw.owner, v1)).json()["data"]
    assert release["status"] == "owner_approved"
    data = (await rw.approve(rw.it_admin, release["id"])).json()["data"]
    assert data["status"] == "failed", data
    assert data["error_code"] == "SERVICE_HEALTH_CHECK_FAILED"
    assert data["deployment"]["status"] == "failed"
    assert data["deployment"]["triggered_by"] == "release"
    application, _ = await rw.w.load()
    assert application.current_version_id is None
    # 失敗後可以重新申請（同一個應用沒有進行中的申請）
    rw.w.containers.bad_digests.clear()
    assert (await rw.request(rw.owner, v1)).status_code == 201


async def test_runtime_unavailable_is_503_on_create_and_null_in_preview(
    rw: ReleaseWorld,
) -> None:
    v1 = await rw.tested_version()

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    rw.w.app.state.runtime_transport = httpx.MockTransport(down)
    response = await rw.request(rw.member, v1)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "RUNTIME_UNAVAILABLE"
    preview = await _preview(rw, v1)
    assert preview["schema_check"] is None and preview["can_request"] is False
    assert preview["gates_passed"] is True


async def test_queue_unavailable_fails_the_release(rw: ReleaseWorld) -> None:
    v1 = await rw.tested_version()
    release = (await rw.request(rw.member, v1)).json()["data"]

    def broken(_: uuid.UUID) -> None:
        raise RuntimeError("broker down")

    rw.w.app.state.enqueue_release = broken
    try:
        response = await rw.approve(rw.owner, release["id"])
    finally:
        del rw.w.app.state.enqueue_release
    assert response.status_code == 503
    row = await rw.row(release["id"])
    assert row.status == "failed" and row.error_code == "QUEUE_UNAVAILABLE"
    [event] = await rw.outbox("release.failed")
    assert event.payload["release"]["error_code"] == "QUEUE_UNAVAILABLE"
    # 失敗後可以重新申請
    assert (await rw.request(rw.member, v1)).status_code == 201
