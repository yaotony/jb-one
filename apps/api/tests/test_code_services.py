"""程式碼服務與建置（P4-c #51）：手動建置的狀態機與 SSE、腳本化失敗、Gitea 狀態回報、
秘密掃描與 Dockerfile 檢查、併發上限排隊、重試、日誌與 diff、權限矩陣。

- Gitea：`jb_one_git.testing.FakeGitClient`（api 用 `app.state.git_client`，sandbox-worker 用
  `override_build_runtime(git_factory=...)`；兩邊同一個假 repo）。
- Sandbox：`jb_one_sandbox.testing.FakeSandbox`（腳本化結果；
  秘密掃描與 Dockerfile 檢查跑 repo 裡的真檔案）。
- Celery：eager，`POST /services/{id}/builds` 回應前就在同一個請求裡跑完建置。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.build_settings import BuildLogSettings
from app.core.permissions import AUDITOR, GENERAL_USER, IT_ADMIN
from app.models import CodeService, CodeServiceBuild
from app.services.code_services import create_build
from jb_one_codegen import render_repo
from jb_one_git.testing import FakeGitClient
from jb_one_sandbox import SandboxSettings
from jb_one_sandbox.testing import FakeSandbox, Script
from jb_one_worker.build_runtime import BuildWorkerSettings, override_build_runtime
from jb_one_worker.builds import release_and_dispatch
from jb_one_worker.celery_app import celery_app
from jb_one_worker.concurrency import try_acquire
from tests.auth_helpers import audit_rows
from tests.conftest import ClientFactory, create_user
from tests.project_helpers import PROJECTS, Actor, add_member, sign_in
from tests.task_helpers import TICKET, SseEvent, open_sse

pytestmark = pytest.mark.integration

API = "/api/v1"
SECRET_KEY = "test-secrets-encryption-key-0123456789abcdef"
BRANCH = "feature/report"
SERVICE = "report_api"
CONTRACT = {"endpoints": [{"method": "GET", "path": "/items", "summary": "列出項目"}]}
# 既有檢查之後是三項資安掃描（P5-c #74）
EXPECTED_CHECKS = [
    "build",
    "secret_scan",
    "dockerfile_user",
    "ruff",
    "mypy",
    "pytest",
    "semgrep",
    "trivy_image",
    "gitleaks",
]
# 執行時才拼出來的假秘密（repo 原始碼不出現完整樣式，CI 的 gitleaks 會掃）
FAKE_AWS_KEY = "AKIA" + "Q7XK2M9PLR4TB6WZ"


@dataclass
class World:
    app: FastAPI
    fake: FakeGitClient
    sandbox: FakeSandbox
    owner: Actor
    member: Actor
    outsider: Actor
    auditor: Actor
    it_admin: Actor
    nobody: Actor
    project_id: str
    application_id: str
    repo: str
    service_id: str
    log_root: Path
    database_url: str
    redis_url: str
    key_prefix: str
    tokens_seen: list[str] = field(default_factory=list)

    async def trigger(self, actor: Actor | None = None, branch: str = BRANCH) -> Any:
        return await (actor or self.owner).post(
            f"{API}/services/{self.service_id}/builds", {"branch": branch}
        )

    async def commit(self, branch: str, files: dict[str, str | None]) -> str:
        info = await self.fake.commit_files(
            self.repo, branch, files, f"update {branch}", base_branch=BRANCH
        )
        return info.sha

    def worker_settings(self, limit: int = 2) -> BuildWorkerSettings:
        return BuildWorkerSettings(
            database_url=self.database_url,
            redis_url=self.redis_url,
            secrets_encryption_key=SECRET_KEY,
            build_log_root=str(self.log_root),
            sandbox_max_concurrent_builds=limit,
            build_redis_key_prefix=self.key_prefix,
        )

    @contextmanager
    def worker(self, limit: int = 2) -> Iterator[None]:
        def git_factory(token: str) -> FakeGitClient:
            self.tokens_seen.append(token)
            return self.fake

        previous = celery_app.conf.task_always_eager
        celery_app.conf.task_always_eager = True
        try:
            with override_build_runtime(
                settings=self.worker_settings(limit),
                sandbox=SandboxSettings(),
                git_factory=git_factory,
                runner_factory=self.sandbox.factory,
            ):
                yield
        finally:
            celery_app.conf.task_always_eager = previous

    async def ticket(self, actor: Actor | None = None) -> str:
        response = await (actor or self.owner).post(TICKET, {"project_id": self.project_id})
        assert response.status_code == 200, response.text
        ticket: str = response.json()["data"]["ticket"]
        return ticket

    async def build_events(self, until: str) -> list[SseEvent]:
        """從頭補發 Project 事件流，回傳 build.* 事件（讀到 `until` 為止）。"""
        stream = await open_sse(
            self.app,
            f"{API}/projects/{self.project_id}/events?ticket={await self.ticket()}&last_event_id=0",
        )
        try:
            events = await stream.wait_for(lambda evs: any(e.event == until for e in evs), 10)
        finally:
            await stream.close()
        return [e for e in events if e.event.startswith("build.")]


async def _sign(client: Any, database_url: str, *roles: str) -> Actor:
    return await sign_in(client, await create_user(database_url, roles=roles))


@pytest.fixture
async def world(
    migrated_database: str, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> AsyncIterator[World]:
    fake = FakeGitClient()
    holder: list[FastAPI] = []
    log_root = tmp_path / "build-logs"

    def configure(app: FastAPI) -> None:
        app.state.git_client = fake
        app.state.build_settings = BuildLogSettings(build_log_root=str(log_root))
        holder.append(app)

    async with make_auth_client(configure=configure, secrets_encryption_key=SECRET_KEY) as client:
        db = migrated_database
        owner = await _sign(client, db, GENERAL_USER)
        member = await _sign(client, db, GENERAL_USER)
        outsider = await _sign(client, db, GENERAL_USER)
        auditor = await _sign(client, db, AUDITOR)
        it_admin = await _sign(client, db, IT_ADMIN)
        nobody = await _sign(client, db)
        created = await owner.post(PROJECTS, {"name": "工時統計"})
        assert created.status_code == 201, created.text
        project = created.json()["data"]
        assert (await add_member(owner, project["id"], member.account)).status_code == 201
        application = (await owner.get(f"{PROJECTS}/{project['id']}/application")).json()["data"]
        repo = application["gitea_repo"]
        assert repo and application["repo"]["status"] == "ready"
        files: dict[str, str | None] = dict(render_repo([("api", SERVICE, CONTRACT)]))
        await fake.commit_files(repo, BRANCH, files, "add report_api")
        synced = await owner.post(
            f"{API}/applications/{application['id']}/services/sync", {"branch": BRANCH}
        )
        assert synced.status_code == 200, synced.text
        [service] = synced.json()["data"]
        yield World(
            app=holder[-1],
            fake=fake,
            sandbox=FakeSandbox(),
            owner=owner,
            member=member,
            outsider=outsider,
            auditor=auditor,
            it_admin=it_admin,
            nobody=nobody,
            project_id=project["id"],
            application_id=application["id"],
            repo=repo,
            service_id=service["id"],
            log_root=log_root,
            database_url=db,
            redis_url=redis_url,
            key_prefix=f"jb-one-test:builds:{uuid.uuid4().hex}",
        )


def check_map(build: dict[str, Any]) -> dict[str, str]:
    return {check["name"]: check["status"] for check in build["checks"]}


# ---- 手動建置：queued → building → checking → passed ----


async def test_manual_build_passes_with_checks_digest_sse_and_gitea_success(world: World) -> None:
    queued: list[uuid.UUID] = []
    world.app.state.enqueue_build = queued.append  # 先攔下來，看得到 queued
    response = await world.trigger()
    assert response.status_code == 202, response.text
    build = response.json()["data"]
    assert build["status"] == "queued"
    assert (build["trigger"], build["git_branch"], build["attempt"]) == ("manual", BRANCH, 1)
    assert build["git_commit"] == world.fake.repo(world.repo).branches[BRANCH].head
    assert queued == [uuid.UUID(build["id"])]

    del world.app.state.enqueue_build
    from jb_one_worker.build_tasks import enqueue_build

    with world.worker():
        enqueue_build(uuid.UUID(build["id"]))
    detail = (await world.owner.get(f"{API}/builds/{build['id']}")).json()["data"]

    assert detail["status"] == "passed"
    assert [c["name"] for c in detail["checks"]] == EXPECTED_CHECKS
    assert set(check_map(detail).values()) == {"passed"}
    assert detail["image_digest"].startswith("sha256:")
    assert detail["duration_ms"] is not None and detail["finished_at"] is not None
    assert detail["failed_checks"] == [] and detail["error_code"] is None
    assert detail["has_log"] is True and detail["can_manage"] is True

    # SSE（Project 事件流）：started → 每項檢查一個 check → completed；手動建置沒有 task_id
    events = await world.build_events("build.completed")
    checks = len(EXPECTED_CHECKS)
    assert [e.event for e in events] == [
        "build.started",
        *["build.check"] * checks,
        "build.completed",
    ]
    assert [e.data["payload"]["build"]["status"] for e in events] == [
        "building",
        *["checking"] * checks,
        "passed",
    ]
    assert [e.data["payload"]["check"]["name"] for e in events[1:-1]] == EXPECTED_CHECKS
    assert all(e.data["task_id"] is None for e in events)
    assert events[-1].data["payload"]["build"]["image_digest"] == detail["image_digest"]

    # Gitea 狀態檢查（main 分支保護要求的 context）先 pending 再 success
    assert world.fake.repo(world.repo).statuses[detail["git_commit"]] == {
        "jb-one/checks": "success"
    }
    assert world.fake.calls.count("set_status") == 2
    # sandbox-worker 用的是這個 repo 的 Agent token（不是 Gitea 管理 token）
    [agent_token] = world.fake.repo(world.repo).tokens
    assert world.tokens_seen == [agent_token.token]
    assert world.sandbox.calls == [
        "build:report_api",
        "run_checks:report_api",
        "scan:report_api",  # 資安掃描在既有檢查之後（P5-c #74）
        "release:report_api",
    ]

    log = (await world.owner.get(f"{API}/builds/{build['id']}/log")).json()["data"]
    assert log["available"] is True and "開始建置 report_api" in log["content"]
    services = (
        await world.member.get(f"{API}/applications/{world.application_id}/services")
    ).json()
    assert services["data"][0]["current_build"]["status"] == "passed"
    actions = {row.action for row in await audit_rows(world.database_url, user_id=world.owner.id)}
    assert {"code_service.sync", "code_service.build.trigger"} <= actions


# ---- 腳本化失敗、重試 ----


async def test_scripted_failure_then_retry_passes(world: World) -> None:
    world.sandbox = FakeSandbox(
        scripts={
            SERVICE: Script(failed_checks={"pytest": "2 個測試失敗"}),
            (SERVICE, 2): Script(),
        }
    )
    with world.worker():
        failed = (await world.trigger()).json()["data"]
    assert failed["status"] == "failed"
    assert failed["failed_checks"] == ["pytest"]
    assert failed["error_code"] == "CHECKS_FAILED" and "pytest" in failed["error_message"]
    assert check_map(failed)["pytest"] == "failed" and check_map(failed)["ruff"] == "passed"
    assert failed["image_digest"]  # image 有建出來，只是檢查沒過
    events = await world.build_events("build.failed")
    assert events[0].event == "build.started" and events[-1].event == "build.failed"
    assert events[-1].data["payload"]["build"]["failed_checks"] == ["pytest"]
    assert world.fake.repo(world.repo).statuses[failed["git_commit"]]["jb-one/checks"] == "failure"

    # 成員不能重試；owner 重試 → 同一個 commit、attempt 2、腳本改為通過
    assert (await world.member.post(f"{API}/builds/{failed['id']}/retry", {})).status_code == 403
    with world.worker():
        retried = await world.owner.post(f"{API}/builds/{failed['id']}/retry", {})
    assert retried.status_code == 202, retried.text
    second = retried.json()["data"]
    assert (second["attempt"], second["retry_of"], second["status"]) == (2, failed["id"], "passed")
    assert second["git_commit"] == failed["git_commit"]
    assert world.fake.repo(world.repo).statuses[failed["git_commit"]]["jb-one/checks"] == "success"
    # 通過的建置不能重試
    again = await world.owner.post(f"{API}/builds/{second['id']}/retry", {})
    assert again.status_code == 409
    history = (await world.member.get(f"{API}/services/{world.service_id}/builds")).json()
    assert [b["attempt"] for b in history["data"]] == [2, 1]
    assert history["meta"]["total"] == 2


async def test_image_build_error_and_sandbox_unavailable(world: World) -> None:
    world.sandbox = FakeSandbox(
        scripts={
            SERVICE: Script(build_error="找不到套件 pandas（不在 base image 的離線快取）"),
            (SERVICE, 2): Script(unavailable="連不上 Docker daemon"),
        }
    )
    with world.worker():
        failed = (await world.trigger()).json()["data"]
        retried = (await world.owner.post(f"{API}/builds/{failed['id']}/retry", {})).json()["data"]
    assert [c["name"] for c in failed["checks"]] == ["build"]
    assert failed["error_code"] == "SANDBOX_BUILD_FAILED" and failed["image_digest"] is None
    assert retried["error_code"] == "SANDBOX_UNAVAILABLE"
    # Sandbox 本身的問題回報為 error（不是程式碼的錯）
    assert world.fake.repo(world.repo).statuses[retried["git_commit"]]["jb-one/checks"] == "error"


# ---- 秘密掃描、Dockerfile ----


async def test_secret_in_code_and_dockerfile_without_user_fail_the_build(world: World) -> None:
    await world.commit(
        "feature/secret",
        {f"{SERVICE}/service/vendor.py": f'VENDOR_KEY = "{FAKE_AWS_KEY}"\n'},
    )
    await world.commit(
        "feature/root",
        {f"{SERVICE}/Dockerfile": "FROM python:3.13-slim\nCOPY . /app\nCMD ['python']\n"},
    )
    with world.worker():
        secret = (await world.trigger(branch="feature/secret")).json()["data"]
        root = (await world.trigger(branch="feature/root")).json()["data"]

    assert secret["status"] == "failed" and secret["failed_checks"] == ["secret_scan"]
    [scan] = [c for c in secret["checks"] if c["name"] == "secret_scan"]
    assert scan["details"] == ["service/vendor.py:1 aws_access_key（AKIA***）"]
    log = (await world.owner.get(f"{API}/builds/{secret['id']}/log")).json()["data"]["content"]
    detail_text = (await world.owner.get(f"{API}/builds/{secret['id']}")).text
    assert FAKE_AWS_KEY not in log and FAKE_AWS_KEY not in detail_text

    assert root["status"] == "failed" and root["failed_checks"] == ["dockerfile_user"]
    [docker] = [c for c in root["checks"] if c["name"] == "dockerfile_user"]
    assert "沒有 USER" in docker["summary"]


# ---- 併發上限 ----


async def test_builds_over_the_concurrency_limit_stay_queued_then_run_fifo(world: World) -> None:
    limit = 2
    from redis.asyncio import Redis

    redis: Redis = Redis.from_url(world.redis_url, decode_responses=True)
    running = f"{world.key_prefix}:running"
    busy = [uuid.uuid4(), uuid.uuid4()]  # 模擬另外兩個正在跑的建置
    try:
        for slot in busy:
            assert await try_acquire(redis, running, slot, limit=2, ttl_seconds=600)
        with world.worker(limit=2):
            third = (await world.trigger()).json()["data"]
            fourth = (await world.trigger()).json()["data"]
            assert (third["status"], fourth["status"]) == ("queued", "queued")
            waiting = await redis.zrange(f"{world.key_prefix}:waiting", 0, -1)
            assert waiting == [third["id"], fourth["id"]]
            assert world.sandbox.calls == []

            # 一個名額空出來 → 只派送最早排隊的第 3 個（第 4 個要等第 3 個結束釋放名額才接著跑）
            from jb_one_worker.build_runtime import open_build_resources

            async with open_build_resources() as resources:
                assert resources.settings.sandbox_max_concurrent_builds == limit
                assert await release_and_dispatch(resources, busy[0]) == [third["id"]]
        third_now = (await world.owner.get(f"{API}/builds/{third['id']}")).json()["data"]
        fourth_now = (await world.owner.get(f"{API}/builds/{fourth['id']}")).json()["data"]
        assert (third_now["status"], fourth_now["status"]) == ("passed", "passed")
        assert third_now["finished_at"] <= fourth_now["started_at"]  # FIFO
        assert await redis.zrange(f"{world.key_prefix}:waiting", 0, -1) == []
        # busy[1] 仍佔著名額，所以同一時間最多只有 1 個建置在跑（未超過上限 2）
        assert await redis.zrange(running, 0, -1) == [str(busy[1])]
    finally:
        await redis.delete(running, f"{world.key_prefix}:waiting")
        await redis.aclose()


# ---- diff ----


async def test_diff_for_branch_build_and_pull_request_build(world: World) -> None:
    with world.worker():
        build = (await world.trigger()).json()["data"]
    diff = (await world.member.get(f"{API}/builds/{build['id']}/diff")).json()["data"]
    assert diff["source"] == "branch" and diff["pr_number"] is None
    assert diff["head"] == build["git_commit"] and diff["base"] == "main"
    assert f"+++ b/{SERVICE}/service/main.py" in diff["diff"]
    assert diff["files_changed"] > 5 and diff["truncated"] is False

    pr = await world.fake.open_pr(world.repo, head=BRANCH, title="新增 report_api")
    engine = create_async_engine(world.database_url)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            service = await session.get(CodeService, uuid.UUID(world.service_id))
            assert service is not None
            agent_build = await create_build(
                session,
                service,
                trigger="agent",
                branch=BRANCH,
                commit=pr.head_sha,
                pr_number=pr.number,
            )
            await session.commit()
            agent_build_id = agent_build.id
    finally:
        await engine.dispose()
    pr_diff = (await world.member.get(f"{API}/builds/{agent_build_id}/diff")).json()["data"]
    assert (pr_diff["source"], pr_diff["pr_number"], pr_diff["head"]) == (
        "pull_request",
        pr.number,
        BRANCH,
    )
    assert pr_diff["diff"] == await world.fake.get_diff(world.repo, pr.number)


# ---- 驗證與錯誤 ----


async def test_trigger_validation_and_queue_failure(world: World) -> None:
    missing = await world.trigger(branch="feature/missing")
    assert missing.status_code == 422
    bad = await world.owner.post(f"{API}/services/{world.service_id}/builds", {"branch": "../x"})
    assert bad.status_code == 422

    def broken(_: uuid.UUID) -> None:
        raise ConnectionError("broker down")

    world.app.state.enqueue_build = broken
    response = await world.trigger()
    assert response.status_code == 503
    engine = create_async_engine(world.database_url)
    try:
        async with AsyncSession(engine) as session:
            latest = await session.scalar(
                select(CodeServiceBuild)
                .where(CodeServiceBuild.service_id == uuid.UUID(world.service_id))
                .order_by(CodeServiceBuild.created_at.desc())
            )
    finally:
        await engine.dispose()
    assert latest is not None
    assert (latest.status, latest.error_code) == ("failed", "QUEUE_UNAVAILABLE")

    world.app.state.git_client = None
    assert (await world.trigger()).status_code == 503


async def test_sync_requires_valid_manifest(world: World) -> None:
    sync = f"{API}/applications/{world.application_id}/services/sync"
    assert (
        await world.owner.post(sync, {"branch": "main"})
    ).status_code == 422  # main 沒有 manifest
    await world.commit("feature/bad-manifest", {"jb-one.manifest.json": '{"services": 1}'})
    assert (await world.owner.post(sync, {"branch": "feature/bad-manifest"})).status_code == 422
    assert (await world.member.post(sync, {"branch": BRANCH})).status_code == 403


# ---- 權限矩陣 ----


async def test_permission_matrix(world: World) -> None:
    with world.worker():
        build = (await world.trigger()).json()["data"]
    reads = [
        f"{API}/applications/{world.application_id}/services",
        f"{API}/services/{world.service_id}",
        f"{API}/services/{world.service_id}/builds",
        f"{API}/builds/{build['id']}",
        f"{API}/builds/{build['id']}/log",
        f"{API}/builds/{build['id']}/diff",
    ]
    for path in reads:
        for actor in (world.owner, world.member, world.auditor, world.it_admin):
            assert (await actor.get(path)).status_code == 200, (path, actor.account.username)
        assert (await world.outsider.get(path)).status_code == 404, path
        assert (await world.nobody.get(path)).status_code == 403, path
    # 不存在的服務、建置：看得到的人也只拿到 404
    for path in (f"{API}/services/{uuid.uuid4()}", f"{API}/builds/{uuid.uuid4()}"):
        assert (await world.member.get(path)).status_code == 404

    member_view = (await world.member.get(f"{API}/services/{world.service_id}")).json()["data"]
    owner_view = (await world.owner.get(f"{API}/services/{world.service_id}")).json()["data"]
    assert (member_view["can_manage"], owner_view["can_manage"]) == (False, True)

    world.sandbox = FakeSandbox(scripts={SERVICE: Script(failed_checks={"ruff": "格式不符"})})
    with world.worker():
        assert (await world.trigger(world.member)).status_code == 403
        assert (await world.trigger(world.auditor)).status_code == 403
        assert (await world.trigger(world.outsider)).status_code == 404
        assert (await world.trigger(world.nobody)).status_code == 403
        failed = (await world.trigger(world.it_admin)).json()["data"]  # applications.manage
        assert failed["status"] == "failed"
        retry = f"{API}/builds/{failed['id']}/retry"
        assert (await world.member.post(retry, {})).status_code == 403
        assert (await world.outsider.post(retry, {})).status_code == 404
        assert (await world.owner.post(retry, {})).status_code == 202


# ---- 非預期例外、卡住的建置 ----


async def test_unexpected_runner_exception_marks_build_failed(world: World) -> None:
    """runner 丟非預期例外（例如 Docker 讀取逾時）。

    建置不能卡在 building，要 failed＋Gitea error。
    """
    world.sandbox = FakeSandbox(scripts={SERVICE: Script(crash="docker read timeout")})
    with world.worker():
        build = (await world.trigger()).json()["data"]
    assert build["status"] == "failed"
    assert build["error_code"] == "INTERNAL_ERROR" and "RuntimeError" in build["error_message"]
    events = await world.build_events("build.failed")
    assert [e.event for e in events] == ["build.started", "build.failed"]
    assert world.fake.repo(world.repo).statuses[build["git_commit"]]["jb-one/checks"] == "error"
    # 名額有釋放：下一次建置照常執行
    world.sandbox = FakeSandbox()
    with world.worker(limit=1):
        assert (await world.trigger()).json()["data"]["status"] == "passed"


async def test_stale_running_build_can_be_retried(world: World) -> None:
    queued: list[uuid.UUID] = []
    world.app.state.enqueue_build = queued.append
    build = (await world.trigger()).json()["data"]
    retry = f"{API}/builds/{build['id']}/retry"
    assert (await world.owner.post(retry, {})).status_code == 409  # 剛排隊的不能重試
    engine = create_async_engine(world.database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                update(CodeServiceBuild)
                .where(CodeServiceBuild.id == uuid.UUID(build["id"]))
                .values(status="building", created_at=datetime.now(UTC) - timedelta(hours=3))
            )
    finally:
        await engine.dispose()
    del world.app.state.enqueue_build
    with world.worker():
        retried = await world.owner.post(retry, {})
    assert retried.status_code == 202, retried.text
    assert retried.json()["data"]["status"] == "passed"
    old = (await world.owner.get(f"{API}/builds/{build['id']}")).json()["data"]
    assert (old["status"], old["error_code"]) == ("failed", "STALE_BUILD")
