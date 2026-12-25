"""AI Agent 中心 › 任務管理 API（#31）：列表篩選分頁、權限、日誌存取與遮罩。

任務與執行紀錄直接寫進資料庫（`task_seed.py`），不需要 worker 與假 Provider。
身分：member（發起人）、teammate（同專案另一位成員）、outsider（非成員）、auditor（agents.read，
看得到全部專案）、admin（IT Admin，有 ai.tasks.manage）。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.core.permissions import AUDITOR, GENERAL_USER, IT_ADMIN
from tests.conftest import ClientFactory
from tests.project_helpers import (
    Actor,
    add_member,
    create_department,
    create_user_in,
    make_project,
    sign_in,
)
from tests.task_seed import ExecutionSpec, SeededTask, seed_task

pytestmark = pytest.mark.integration

TASKS = "/api/v1/ai/tasks"
NOW = datetime.now(UTC)

API_KEY = "sk-ant-api03-SECRETKEYVALUE1234567890"
BEARER = "Bearer abc123.def456.ghi789tokenvalue"
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
PLAIN_PROMPT = "ORIGINAL-PROMPT-BEFORE-MASKING 王小明 身分證 A123456789"
RAW_TEXT = "RAW-USER-TEXT-UNMASKED"
TOKEN_VALUE = "tok_live_9f8e7d6c5b4a"


@dataclass
class World:
    database_url: str
    member: Actor
    teammate: Actor
    outsider: Actor
    auditor: Actor
    admin: Actor
    project: dict[str, Any]

    @property
    def project_id(self) -> uuid.UUID:
        return uuid.UUID(str(self.project["id"]))

    async def seed(self, **kwargs: Any) -> SeededTask:
        return await seed_task(
            self.database_url,
            project_id=self.project_id,
            created_by=self.member.id,
            **kwargs,
        )

    async def listing(self, actor: Actor | None = None, /, **params: Any) -> Any:
        query: dict[str, Any] = {"project_id": str(self.project_id), "page_size": 100, **params}
        return await (actor or self.admin).get(TASKS, **query)


@pytest.fixture
async def world(migrated_database: str, make_auth_client: ClientFactory) -> AsyncIterator[World]:
    db = migrated_database
    dept = await create_department(db)
    async with make_auth_client() as client:
        member = await sign_in(client, await create_user_in(db, dept, GENERAL_USER))
        teammate = await sign_in(client, await create_user_in(db, dept, GENERAL_USER))
        outsider = await sign_in(client, await create_user_in(db, dept, GENERAL_USER))
        auditor = await sign_in(client, await create_user_in(db, dept, AUDITOR))
        admin = await sign_in(client, await create_user_in(db, dept, IT_ADMIN))
        project = await make_project(member, "任務管理測試專案")
        added = await add_member(member, str(project["id"]), teammate.account)
        assert added.status_code == 201
        yield World(db, member, teammate, outsider, auditor, admin, project)


# ---- 列表：權限 ----


async def test_list_requires_manage_or_agents_read(world: World) -> None:
    await world.seed()
    anonymous = await world.member.client.get(TASKS)
    assert anonymous.status_code == 401
    assert (await world.listing(world.member)).status_code == 403
    assert (await world.listing(world.teammate)).status_code == 403
    assert (await world.listing(world.outsider)).status_code == 403
    for reader in (world.auditor, world.admin):  # agents.read／ai.tasks.manage
        response = await world.listing(reader)
        assert response.status_code == 200, response.text
        assert response.json()["meta"]["total"] == 1


# ---- 列表：欄位與彙總 ----


async def test_list_item_fields_and_usage_aggregation(world: World) -> None:
    seeded = await world.seed(
        status="running",
        executions=[
            ExecutionSpec(token_input=1000, token_output=500, cost_twd="1.5"),
            ExecutionSpec(
                token_input=200, token_output=100, cost_twd="0.25", attempt=2, status="running"
            ),
        ],
    )
    items = (await world.listing()).json()["data"]
    assert len(items) == 1
    item = items[0]
    assert item["id"] == str(seeded.parent_id)
    assert item["project_name"] == "任務管理測試專案"
    assert item["created_by"] == str(world.member.id)
    assert item["creator_username"] == world.member.account.username
    assert item["creator_employee_no"] == world.member.account.employee_no
    assert item["agent_code"] == "A01"
    # 目前階段＝第一個還沒成功的可執行階段（未實作的架構設計不算）
    assert (item["current_agent_code"], item["current_stage"]) == ("A02", "requirement")
    assert item["current_stage_name"] == "需求分析"
    assert item["status"] == "running"
    assert item["started_at"] is not None
    assert item["completed_at"] is None
    assert item["input_tokens"] == 1200
    assert item["output_tokens"] == 600
    assert item["cost_twd"] == 1.75
    assert item["cancel_requested"] is False
    assert (item["retry_count"], item["max_retries"]) == (0, 2)
    assert item["queue_position"] is None
    assert item["error"] is None


async def test_list_shows_failure_and_queue_position(world: World) -> None:
    error = {
        "code": "timeout",
        "message": "模型逾時",
        "stage": "requirement",
        "suggestion": "請重新執行",
        "detail_code": "AI_TASK_TIMEOUT",
    }
    failed = await world.seed(status="failed", error=error, completed_at=NOW)
    queued = await world.seed(status="queued", result={"queue_position": 3})
    by_id = {item["id"]: item for item in (await world.listing()).json()["data"]}
    assert by_id[str(failed.parent_id)]["error"]["detail_code"] == "AI_TASK_TIMEOUT"
    assert by_id[str(failed.parent_id)]["error"]["suggestion"] == "請重新執行"
    assert by_id[str(queued.parent_id)]["queue_position"] == 3


# ---- 列表：篩選、排序、分頁 ----


async def test_list_filters_sort_and_pagination(world: World) -> None:
    old = NOW - timedelta(days=10)
    mid = NOW - timedelta(days=5)
    a = await world.seed(
        status="succeeded",
        created_at=old,
        completed_at=old,
        executions=[ExecutionSpec(token_input=10, token_output=10, cost_twd="3")],
    )
    b = await world.seed(
        status="failed",
        created_at=mid,
        completed_at=mid,
        executions=[ExecutionSpec(token_input=30, token_output=30, cost_twd="1")],
    )
    c = await world.seed(
        status="running",
        created_at=NOW - timedelta(hours=1),
        executions=[ExecutionSpec(token_input=20, token_output=20, cost_twd="2")],
    )

    def ids(response: Any) -> list[str]:
        assert response.status_code == 200, response.text
        return [item["id"] for item in response.json()["data"]]

    ordered = [str(c.parent_id), str(b.parent_id), str(a.parent_id)]
    assert ids(await world.listing()) == ordered  # 預設 -created_at
    assert ids(await world.listing(sort="created_at")) == ordered[::-1]
    assert ids(await world.listing(sort="-cost_twd")) == [
        str(a.parent_id),
        str(c.parent_id),
        str(b.parent_id),
    ]
    assert ids(await world.listing(sort="input_tokens")) == [
        str(a.parent_id),
        str(c.parent_id),
        str(b.parent_id),
    ]

    assert ids(await world.listing(status="failed")) == [str(b.parent_id)]
    assert ids(await world.listing(status="cancelled")) == []
    # 時間區間（建立時間）
    window = await world.listing(
        **{
            "from": (NOW - timedelta(days=7)).isoformat(),
            "to": (NOW - timedelta(days=2)).isoformat(),
        }
    )
    assert ids(window) == [str(b.parent_id)]
    assert ids(await world.listing(**{"from": (NOW - timedelta(days=11)).isoformat()})) == ordered
    # Agent：父任務 A01，或任一階段的 Agent（A02、A03）
    assert len(ids(await world.listing(agent_code="A01"))) == 3
    assert len(ids(await world.listing(agent_code="A03"))) == 3
    assert ids(await world.listing(agent_code="A09")) == []
    # 專案篩選：別的專案的任務不會混進來
    other = await make_project(world.member, "另一個專案")
    elsewhere = await seed_task(
        world.database_url, project_id=uuid.UUID(str(other["id"])), created_by=world.member.id
    )
    unfiltered = await world.admin.get(TASKS, page_size=200)
    assert str(elsewhere.parent_id) in {i["id"] for i in unfiltered.json()["data"]}
    assert str(elsewhere.parent_id) not in ids(await world.listing())
    only_other = await world.admin.get(TASKS, project_id=str(other["id"]))
    assert [i["id"] for i in only_other.json()["data"]] == [str(elsewhere.parent_id)]

    # 分頁：每頁 2 筆
    first = await world.listing(page_size=2)
    meta = first.json()["meta"]
    assert (meta["page"], meta["page_size"], meta["total"]) == (1, 2, 3)
    assert ids(first) == ordered[:2]
    assert ids(await world.listing(page_size=2, page=2)) == ordered[2:]
    assert ids(await world.listing(page_size=2, page=3)) == []


async def test_list_rejects_bad_parameters(world: World) -> None:
    assert (await world.listing(sort="password")).status_code == 422
    assert (await world.listing(status="exploded")).status_code == 422
    assert (await world.listing(page=0)).status_code == 422
    reversed_range = await world.listing(
        **{"from": NOW.isoformat(), "to": (NOW - timedelta(days=1)).isoformat()}
    )
    assert reversed_range.status_code == 422


async def test_list_excludes_child_tasks(world: World) -> None:
    seeded = await world.seed()
    ids = {i["id"] for i in (await world.listing()).json()["data"]}
    assert ids == {str(seeded.parent_id)}


# ---- 明細表頭 ----


async def test_overview_resolves_parent_and_checks_permission(world: World) -> None:
    seeded = await world.seed(executions=[ExecutionSpec(token_input=5, cost_twd="0.5")])
    for task_id in (seeded.parent_id, seeded.requirement_id):
        response = await world.admin.get(f"{TASKS}/{task_id}/overview")
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert data["id"] == str(seeded.parent_id)
        assert data["project_name"] == "任務管理測試專案"
        assert data["input_tokens"] == 5
    assert (await world.auditor.get(f"{TASKS}/{seeded.parent_id}/overview")).status_code == 200
    assert (await world.member.get(f"{TASKS}/{seeded.parent_id}/overview")).status_code == 403
    assert (await world.admin.get(f"{TASKS}/{uuid.uuid4()}/overview")).status_code == 404


# ---- 日誌：存取 ----


def _log_entries() -> list[dict[str, Any]]:
    return [
        {
            "at": "2026-12-25T00:00:00Z",
            "type": "status",
            "status": "running",
            "stage": "requirement",
        },
        {"at": "2026-12-25T00:00:01Z", "type": "step", "step": "context", "status": "started"},
        {
            "at": "2026-12-25T00:00:02Z",
            "type": "llm_call",
            "step": "generate",
            "model": "claude-sonnet-4-5",
            "input_tokens": 1200,
            "output_tokens": 3400,
            "cost_twd": 1.25,
            "latency_ms": 1800,
        },
    ]


async def test_logs_access_initiator_and_managers_only(world: World) -> None:
    seeded = await world.seed(executions=[ExecutionSpec(log=_log_entries())])
    url = f"{TASKS}/{seeded.parent_id}/logs"
    for allowed in (world.member, world.admin, world.auditor):
        response = await allowed.get(url)
        assert response.status_code == 200, response.text
        assert len(response.json()["data"]) == 1
    # 看得到專案但不是發起人、也不是管理者 → 403；看不到專案 → 404
    assert (await world.teammate.get(url)).status_code == 403
    assert (await world.outsider.get(url)).status_code == 404
    assert (await world.admin.get(f"{TASKS}/{uuid.uuid4()}/logs")).status_code == 404
    # 子任務 id 也一樣判斷
    child_url = f"{TASKS}/{seeded.requirement_id}/logs"
    assert (await world.member.get(child_url)).status_code == 200
    assert (await world.teammate.get(child_url)).status_code == 403


async def test_logs_structure(world: World) -> None:
    seeded = await world.seed(
        executions=[
            ExecutionSpec(token_input=1200, token_output=3400, cost_twd="1.25", log=_log_entries())
        ]
    )
    data = (await world.admin.get(f"{TASKS}/{seeded.parent_id}/logs")).json()["data"]
    execution = data[0]
    assert execution["engine_version"] == "test-engine-1"
    assert execution["model_name"] == "claude-sonnet-4-5"
    assert execution["stage"] == "requirement"
    assert (execution["token_input"], execution["token_output"]) == (1200, 3400)
    assert [entry["type"] for entry in execution["log"]] == ["status", "step", "llm_call"]
    call = execution["log"][2]
    assert (call["model"], call["input_tokens"], call["latency_ms"]) == (
        "claude-sonnet-4-5",
        1200,
        1800,
    )


# ---- 日誌：遮罩 ----


async def test_logs_never_expose_secrets_or_unmasked_text(world: World) -> None:
    dirty: list[dict[str, Any]] = [
        {
            "at": "2026-12-25T00:00:00Z",
            "type": "llm_error",
            "step": "generate",
            "code": "AI_PROVIDER_ERROR",
            "message": f"401 invalid x-api-key {API_KEY}; header Authorization: {BEARER}",
            "api_key": API_KEY,
            "authorization": BEARER,
            "headers": {"X-Api-Key": API_KEY, "Cookie": f"session={TOKEN_VALUE}"},
        },
        {
            "at": "2026-12-25T00:00:01Z",
            "type": "llm_call",
            "step": "generate",
            "model": "claude-sonnet-4-5",
            "input_tokens": 11,
            "output_tokens": 22,
            "prompt": PLAIN_PROMPT,
            "raw": RAW_TEXT,
            "original_text": RAW_TEXT,
            "messages": [{"role": "user", "content": PLAIN_PROMPT}],
            "token": TOKEN_VALUE,
            "note": f"id_token={JWT} 且客戶身分證 A123456789",
        },
        {
            "at": "2026-12-25T00:00:02Z",
            "type": "tool",
            "tool": "read_attachment_text",
            "result": [f"api_key={API_KEY}", {"deep": {"password": "hunter2-secret"}}],
        },
    ]
    seeded = await world.seed(executions=[ExecutionSpec(log=dirty)])
    response = await world.admin.get(f"{TASKS}/{seeded.parent_id}/logs")
    assert response.status_code == 200
    body = response.text
    for secret in (
        API_KEY,
        "SECRETKEYVALUE1234567890",
        "abc123.def456.ghi789tokenvalue",
        JWT,
        "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c",
        PLAIN_PROMPT,
        "ORIGINAL-PROMPT-BEFORE-MASKING",
        RAW_TEXT,
        TOKEN_VALUE,
        "hunter2-secret",
        "A123456789",
    ):
        assert secret not in body, secret
    log = response.json()["data"][0]["log"]
    # 統計欄位與一般文字仍保留
    assert (log[1]["input_tokens"], log[1]["output_tokens"]) == (11, 22)
    assert log[0]["code"] == "AI_PROVIDER_ERROR"
    assert "invalid x-api-key" in log[0]["message"]
    assert log[2]["tool"] == "read_attachment_text"
    assert json.dumps(log[1]["messages"], ensure_ascii=False) == '"[已隱藏]"'
