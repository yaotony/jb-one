"""QA 執行（P5-b1 #75）：api 觸發、worker 執行（runtime 用 ASGI 或假的內部介面）、結果與權限。"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.core.permissions import AUDITOR, GENERAL_USER, IT_ADMIN
from jb_one_worker.qa_runs import QaRunResult
from tests.conftest import ClientFactory, create_user
from tests.project_helpers import add_member, sign_in
from tests.qa_helpers import API, QaWorld, failed_messages, qa_world, set_services
from tests.runtime_crud_helpers import crud_dsl
from tests.runtime_helpers import RuntimeDb, dispose_runtime_app, make_runtime_app, runtime_db

pytestmark = pytest.mark.integration

__all__ = ["runtime_db"]


def _summary_ok(result: QaRunResult | str) -> QaRunResult:
    assert isinstance(result, QaRunResult), result
    return result


async def test_mvp_example_passes_and_writes_everything(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> None:
    async with qa_world(runtime_db, redis_url, make_auth_client, tmp_path) as world:
        # 試用資料：測試環境裡有一筆 Owner 自己的資料，QA 執行前後不能改變
        before = await world.table_counts(world.test_schema)
        qa_run_id = await world.start()
        assert world.enqueued == [qa_run_id]
        queued = (await world.owner.get(f"{API}/qa/runs/{qa_run_id}")).json()["data"]
        assert queued["status"] == "queued" and queued["triggered_by"] == "user"
        assert queued["can_cancel"] is True and queued["can_run"] is True

        result = _summary_ok(await world.run(qa_run_id))
        rows = await world.results(qa_run_id)
        assert result.status == "passed", failed_messages(rows)
        assert set(result.summary["by_type"]) == {"api", "permission", "workflow"}
        assert result.summary["total"] == len(rows) == 20
        assert result.summary["passed"] == 20 and result.summary["failed_cases"] == []

        run = await world.qa_run(qa_run_id)
        assert run.status == "passed" and run.completed_at is not None
        assert (await world.version()).qa_status == "passed"
        # QA schema 用完刪掉；測試環境的資料沒有被動到（ADR-0004）
        assert not await world.schema_exists(world.qa_schema)
        assert await world.table_counts(world.test_schema) == before

        detail = (await world.owner.get(f"{API}/qa/runs/{qa_run_id}")).json()["data"]
        assert detail["status"] == "passed" and len(detail["results"]) == 20
        assert {r["test_case"]["type"] for r in detail["results"]} == {
            "api",
            "permission",
            "workflow",
        }
        logs = (await world.owner.get(f"{API}/qa/runs/{qa_run_id}/logs")).json()["data"]
        assert logs["available"] is True and "QA 結束：passed" in logs["content"]
        assert TEST_SECRET_NOT_IN(logs["content"])
        cases = (
            await world.owner.get(f"{API}/applications/{world.application_id}/test-cases")
        ).json()["data"]
        assert len(cases) == 20 and all(c["source"] == "platform" for c in cases)
        versions = (
            await world.owner.get(f"{API}/applications/{world.application_id}/versions")
        ).json()["data"]
        assert versions[0]["qa_status"] == "passed"

        events = await world.events()
        kinds = [e.event_type for e in events]
        assert kinds[0] == "qa.started" and kinds[-1] == "qa.completed"
        assert "qa.case.completed" in kinds
        assert all(e.task_id is None for e in events)  # 手動執行：和手動部署相同的專案頻道
        completed = events[-1].payload
        assert completed["status"] == "passed" and completed["summary"]["total"] == 20

        # 重跑同一版：沿用同一批 test_cases（fingerprint 唯一）
        again = await world.start()
        _summary_ok(await world.run(again))
        cases_again = (
            await world.owner.get(f"{API}/applications/{world.application_id}/test-cases")
        ).json()["data"]
        assert {c["id"] for c in cases_again} == {c["id"] for c in cases}


def TEST_SECRET_NOT_IN(content: str) -> bool:  # noqa: N802 - 斷言用的小工具
    from tests.runtime_helpers import TEST_INTERNAL_SECRET

    return TEST_INTERNAL_SECRET not in content


async def test_extended_dsl_with_references_unique_pattern_passes(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> None:
    """MVP＋擴充（reference、unique、pattern、department 欄位、多一個角色）：

    平台產生的案例全部通過。
    """
    async with qa_world(runtime_db, redis_url, make_auth_client, tmp_path, dsl=crud_dsl) as world:
        qa_run_id = await world.start()
        result = _summary_ok(await world.run(qa_run_id))
        rows = await world.results(qa_run_id)
        assert result.status == "passed", failed_messages(rows)
        assert result.summary["total"] == len(rows) > 20


# ---- 假的 runtime 內部介面 ----


@asynccontextmanager
async def _tampered(world: QaWorld, mutate: Any) -> AsyncIterator[httpx.AsyncClient]:
    """真的 runtime（ASGI），但 `execute` 的回應先交給 `mutate(請求, 回應)` 改寫。"""
    app = make_runtime_app(world.db, world.redis_url)
    inner = httpx.ASGITransport(app=app, raise_app_exceptions=False)

    class Transport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            response = await inner.handle_async_request(request)
            if not request.url.path.endswith("/execute"):
                return response
            await response.aread()
            payload = mutate(json.loads(request.content), json.loads(response.content))
            return httpx.Response(response.status_code, json=payload)

    try:
        async with httpx.AsyncClient(transport=Transport(), base_url="http://runtime") as client:
            yield client
    finally:
        await dispose_runtime_app(app)


async def test_permission_case_failure_marks_failed_and_lists_cases(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> None:
    """runtime 若讓沒有刪除權限的角色刪成功（DELETE 403 被改成 200），權限案例失敗。"""

    def allow_delete(request: dict[str, Any], response: dict[str, Any]) -> dict[str, Any]:
        data = response["data"]
        if request["method"] == "DELETE" and data["status_code"] == 403:
            data["status_code"] = 200
        return response

    async with qa_world(runtime_db, redis_url, make_auth_client, tmp_path) as world:
        qa_run_id = await world.start()
        result = _summary_ok(
            await world.run(qa_run_id, client_factory=lambda: _tampered(world, allow_delete))
        )
        assert result.status == "failed"
        assert result.summary["by_type"]["permission"]["failed"] >= 1
        titles = {c["title"] for c in result.summary["failed_cases"]}
        assert "需求單：「申請人」的新增、讀取、修改、刪除權限" in titles
        assert all(c["type"] in ("api", "permission") for c in result.summary["failed_cases"])
        assert (await world.version()).qa_status == "failed"
        failed = [r for r, c in await world.results(qa_run_id) if r.status == "failed"]
        assert failed and all("預期 HTTP 403，實際 200" in (r.message or "") for r in failed)
        assert all(r.log_excerpt and '"method": "DELETE"' in r.log_excerpt for r in failed)


async def test_runtime_unavailable_is_error_and_resets_qa_status(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    def factory() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(refuse), base_url="http://runtime")

    async with qa_world(runtime_db, redis_url, make_auth_client, tmp_path) as world:
        qa_run_id = await world.start()
        result = _summary_ok(await world.run(qa_run_id, client_factory=factory))
        assert result.status == "error" and result.error_code == "QA_ENVIRONMENT_UNAVAILABLE"
        assert "ConnectError" in (result.error_message or "")
        run = await world.qa_run(qa_run_id)
        assert run.status == "error" and run.completed_at is not None
        assert (await world.version()).qa_status == "not_run"
        detail = (await world.owner.get(f"{API}/qa/runs/{qa_run_id}")).json()["data"]
        assert detail["error_code"] == "QA_ENVIRONMENT_UNAVAILABLE" and detail["results"] == []
        # 結束後可以重新執行
        assert (await world.trigger()).status_code == 202


async def test_cancel_stops_calling_runtime(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> None:
    calls: list[str] = []
    async with qa_world(runtime_db, redis_url, make_auth_client, tmp_path) as world:
        qa_run_id = await world.start()
        app = make_runtime_app(world.db, world.redis_url)
        inner = httpx.ASGITransport(app=app, raise_app_exceptions=False)

        class Counting(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                calls.append(request.url.path.rsplit("/", 1)[-1])
                if calls.count("execute") == 3:
                    response = await world.owner.post(f"{API}/qa/runs/{qa_run_id}/cancel", {})
                    assert response.status_code == 200, response.text
                    assert response.json()["data"]["status"] == "cancelled"
                return await inner.handle_async_request(request)

        @asynccontextmanager
        async def factory() -> AsyncIterator[httpx.AsyncClient]:
            async with httpx.AsyncClient(transport=Counting(), base_url="http://runtime") as c:
                yield c

        try:
            result = _summary_ok(await world.run(qa_run_id, client_factory=factory))
        finally:
            await dispose_runtime_app(app)
        assert result.status == "cancelled"
        # 取消之後沒有再呼叫 runtime（第 3 次 execute 是取消當下送出的那一個；也沒有 teardown）
        assert calls[0] == "prepare" and calls.count("execute") == 3
        assert "teardown" not in calls
        run = await world.qa_run(qa_run_id)
        assert run.status == "cancelled"
        assert (await world.version()).qa_status == "not_run"
        assert (await world.owner.post(f"{API}/qa/runs/{qa_run_id}/cancel", {})).status_code == 409


async def test_unit_cases_reference_passed_builds_without_sandbox(
    runtime_db: RuntimeDb,
    redis_url: str,
    make_auth_client: ClientFactory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_sandbox(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("QA 不可以觸發建置（Sandbox）")

    monkeypatch.setattr("jb_one_worker.build_tasks.enqueue_build", no_sandbox)
    async with qa_world(runtime_db, redis_url, make_auth_client, tmp_path) as world:
        # 只改 DSL、沒有程式碼服務的版本：沒有 unit 類型
        first = _summary_ok(await world.run(await world.start()))
        assert "unit" not in first.summary["by_type"]

        build_id, failed_build_id = await _code_service_builds(world)
        await set_services(
            world.db.database_url,
            world.version_id,
            {
                "report_api": {
                    "kind": "api",
                    "image_digest": "sha256:" + "a" * 64,
                    "build_id": str(build_id),
                },
                "report_page": {"kind": "page", "image_digest": "sha256:" + "b" * 64},
            },
        )
        qa_run_id = await world.start()
        result = _summary_ok(await world.run(qa_run_id))
        assert result.summary["by_type"]["unit"] == {
            "total": 2,
            "passed": 1,
            "failed": 1,
            "error": 0,
            "skipped": 0,
        }
        assert result.status == "failed"
        units = {c.title: r for r, c in await world.results(qa_run_id) if c.type == "unit"}
        api_result = next(r for t, r in units.items() if "report_api" in t)
        page_result = next(r for t, r in units.items() if "report_page" in t)
        assert api_result.status == "passed" and str(build_id) in (api_result.message or "")
        assert page_result.status == "failed" and str(failed_build_id) not in (
            page_result.message or ""
        )
        assert "還沒有通過的建置" in (page_result.message or "")


async def _code_service_builds(world: QaWorld) -> tuple[uuid.UUID, uuid.UUID]:
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from app.models import CodeService, CodeServiceBuild

    engine = create_async_engine(world.db.database_url)
    try:
        async with AsyncSession(engine) as session:
            api = CodeService(application_id=world.application_id, name="report_api", kind="api")
            page = CodeService(application_id=world.application_id, name="report_page", kind="page")
            session.add_all([api, page])
            await session.flush()
            passed = CodeServiceBuild(
                service_id=api.id,
                trigger="merge",
                git_branch="main",
                git_commit="0123456789abcdef",
                status="passed",
                checks=[{"name": "pytest", "status": "passed", "summary": "12 個測試通過"}],
            )
            failed = CodeServiceBuild(
                service_id=page.id,
                trigger="agent",
                git_branch="agent/page",
                git_commit="fedcba9876543210",
                status="failed",
                checks=[{"name": "vitest", "status": "failed", "summary": "2 個測試失敗"}],
            )
            session.add_all([passed, failed])
            await session.flush()
            ids = (passed.id, failed.id)
            await session.commit()
            return ids
    finally:
        await engine.dispose()


async def test_concurrent_trigger_conflicts_and_undeployed_version(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> None:
    async with qa_world(runtime_db, redis_url, make_auth_client, tmp_path) as world:
        first = await world.trigger()
        assert first.status_code == 202
        second = await world.trigger()
        assert second.status_code == 409
        assert second.json()["error"]["code"] == "QA_RUN_IN_PROGRESS"
        # 沒有部署到測試環境的版本
        from tests.application_helpers import make_version

        undeployed = await make_version(world.db.database_url, world.application)
        await world.owner.post(f"{API}/qa/runs/{first.json()['data']['id']}/cancel", {})
        response = await world.trigger(version_id=str(undeployed))
        assert (
            response.status_code == 409 and response.json()["error"]["code"] == "APP_NOT_DEPLOYED"
        )
        foreign = await world.trigger(version_id=str(uuid.uuid4()))
        assert foreign.status_code == 422


async def test_max_cases_marks_rest_skipped(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> None:
    async with qa_world(runtime_db, redis_url, make_auth_client, tmp_path) as world:
        result = _summary_ok(await world.run(await world.start(), qa_max_cases=5))
        assert result.status == "passed"
        assert result.summary["total"] == 20 and result.summary["skipped"] == 15


async def test_permission_matrix(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> None:
    """成員可觸發、非成員 404、Auditor 可讀但觸發 403、IT Admin 可觸發。"""
    async with qa_world(runtime_db, redis_url, make_auth_client, tmp_path) as world:
        url = world.db.database_url
        client = world.owner.client
        member_account = await create_user(url, roles=(GENERAL_USER,))
        assert (
            await add_member(world.owner, world.project["id"], member_account)
        ).status_code == 201
        member = await sign_in(client, member_account)
        outsider = await sign_in(client, await create_user(url, roles=(GENERAL_USER,)))
        auditor = await sign_in(client, await create_user(url, roles=(AUDITOR,)))
        it_admin = await sign_in(client, await create_user(url, roles=(IT_ADMIN,)))
        runs_url = f"{API}/applications/{world.application_id}/qa/runs"

        created = await world.trigger(member)
        assert created.status_code == 202, created.text
        run_id = created.json()["data"]["id"]
        assert (await outsider.get(runs_url)).status_code == 404
        assert (await world.trigger(outsider)).status_code == 404
        assert (await outsider.get(f"{API}/qa/runs/{run_id}")).status_code == 404
        assert (await outsider.post(f"{API}/qa/runs/{run_id}/cancel", {})).status_code == 404
        listed = (await outsider.get(f"{API}/qa/runs")).json()
        assert all(item["id"] != run_id for item in listed["data"])

        audited = await auditor.get(runs_url)
        assert audited.status_code == 200 and audited.json()["data"][0]["can_run"] is False
        assert (await auditor.get(f"{API}/qa/runs/{run_id}")).status_code == 200
        assert (await auditor.get(f"{API}/qa/runs/{run_id}/logs")).status_code == 200
        assert (
            await auditor.get(f"{API}/applications/{world.application_id}/test-cases")
        ).status_code == 200
        assert (await auditor.post(f"{API}/qa/runs/{run_id}/cancel", {})).status_code == 403
        assert (await member.post(f"{API}/qa/runs/{run_id}/cancel", {})).status_code == 200
        assert (await world.trigger(auditor)).status_code == 403

        by_admin = await world.trigger(it_admin)
        assert by_admin.status_code == 202, by_admin.text
        center = (
            await auditor.get(f"{API}/qa/runs", application_id=str(world.application_id))
        ).json()
        assert {item["id"] for item in center["data"]} == {run_id, by_admin.json()["data"]["id"]}
        assert center["meta"]["pass_rates"][0]["application"]["id"] == str(world.application_id)
        assert center["meta"]["pass_rates"][0]["rate"] is None  # 還沒有完成的執行


async def test_pass_rate_counts_last_30_days(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> None:
    def break_one(request: dict[str, Any], response: dict[str, Any]) -> dict[str, Any]:
        if request["method"] == "DELETE" and response["data"]["status_code"] == 403:
            response["data"]["status_code"] = 200
        return response

    async with qa_world(runtime_db, redis_url, make_auth_client, tmp_path) as world:
        _summary_ok(await world.run(await world.start()))
        _summary_ok(
            await world.run(await world.start(), client_factory=lambda: _tampered(world, break_one))
        )
        center = (
            await world.owner.get(f"{API}/qa/runs", application_id=str(world.application_id))
        ).json()
        [rate] = center["meta"]["pass_rates"]
        assert rate["total"] == 2 and rate["passed"] == 1 and rate["rate"] == 0.5
        statuses = [item["status"] for item in center["data"]]
        assert statuses == ["failed", "passed"]
        only_failed = (await world.owner.get(f"{API}/qa/runs", status="failed")).json()["data"]
        assert {item["status"] for item in only_failed} == {"failed"}
