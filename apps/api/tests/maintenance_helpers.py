"""Maintenance Agent（A12，#57）測試的共用輔助。

- `maintenance_env(...)`：worker 指向測試資料庫／Redis，Gateway 注入 FakeProvider，
  Loki／Prometheus／部署紀錄用假實作，白名單動作的「排入 Celery」換成記錄器，Celery 改 eager
  （`POST /diagnose`、webhook、`scan_incidents` 排的診斷會在同一個呼叫裡跑完）。
- `set_a12(...)`：調整 A12 的啟用狀態與預算、逾時（測試後由 `reset_maintenance` 還原）。
- 假 Provider 腳本：`diagnosis_step(...)`（submit_diagnosis）、`query_step(...)`（唯讀查詢）。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.ops_config import OpsConfig
from app.models import Agent, AgentTask, OpsSetting
from app.services.llm_calls import SqlCallLogStore
from app.services.ops_clients import OpsClients
from app.services.ops_testing import fake_ops_clients
from jb_one_agents.agents.maintenance import SUBMIT_DIAGNOSIS_TOOL_NAME
from jb_one_agents.testing import sample_diagnosis
from jb_one_llm import AIGateway, RedisStateStore
from jb_one_llm.agents_catalog import AGENTS_BY_CODE
from jb_one_llm.testing import FakeProvider, FakeStep, gateway_test_settings
from jb_one_worker.celery_app import celery_app
from jb_one_worker.maintenance.overrides import override_maintenance
from jb_one_worker.runtime import override_runtime
from jb_one_worker.settings import WorkerSettings

DIAGNOSE = "/api/v1/ops/incidents/{id}/diagnose"
ACTIONS = "/api/v1/ops/incidents/{id}/actions"
SETTINGS = "/api/v1/ops/settings"
TEST_QUEUE_PREFIX = "jb-one-test-queue"


def diagnosis_step(call_id: str = "toolu_diag", **overrides: Any) -> FakeStep:
    return FakeStep.reply(
        "",
        tool_calls=[(call_id, SUBMIT_DIAGNOSIS_TOOL_NAME, sample_diagnosis(**overrides))],
        input_tokens=900,
        output_tokens=300,
    )


def query_step(name: str, args: dict[str, Any], call_id: str = "toolu_q") -> FakeStep:
    return FakeStep.reply(
        "", tool_calls=[(call_id, name, args)], input_tokens=600, output_tokens=80
    )


def needs_data_step() -> FakeStep:
    return diagnosis_step(
        decision="needs_data",
        needs_data_reason="懷疑某筆業務資料欄位格式錯誤，要看實際資料才能確認",
        recommended_actions=[
            {"action_code": None, "reason": "請資料負責人確認", "manual_steps": ["檢查該筆資料"]}
        ],
    )


@dataclass
class Enqueued:
    agent_tasks: list[uuid.UUID] = field(default_factory=list)

    def __call__(self, task_id: uuid.UUID) -> None:
        self.agent_tasks.append(task_id)


@contextmanager
def maintenance_env(
    fake: FakeProvider,
    *,
    database_url: str,
    redis_url: str,
    attachment_root: Path,
    clients: OpsClients | None = None,
    queues: tuple[str, ...] = ("agents", "ops"),
    enqueue: Enqueued | None = None,
    dispatch_service_restart: Any = None,
    action_wait_seconds: float | None = None,
) -> Iterator[Enqueued]:
    recorder = enqueue or Enqueued()

    def gateway_factory(factory: async_sessionmaker[AsyncSession], redis: Redis) -> AIGateway:
        return AIGateway(
            gateway_test_settings(
                anthropic_api_key="sk-ant-test-not-real",
                ai_redis_key_prefix=f"jb-one-test:ai:{uuid.uuid4().hex}",
            ),
            state=RedisStateStore(redis),
            call_log=SqlCallLogStore(factory),
            providers=[fake],
        )

    settings = WorkerSettings(
        database_url=database_url,
        redis_url=redis_url,
        attachment_root=str(attachment_root),
        task_redis_key_prefix=f"jb-one-test:tasks:{uuid.uuid4().hex}",
    )
    config = OpsConfig(ops_remediation_queues=",".join(queues))
    previous = celery_app.conf.task_always_eager
    celery_app.conf.task_always_eager = True
    try:
        with (
            override_runtime(settings=settings, gateway_factory=gateway_factory),
            override_maintenance(
                clients=clients or fake_ops_clients(),
                config=config,
                enqueue=recorder,
                dispatch_service_restart=dispatch_service_restart,
                action_wait_seconds=action_wait_seconds,
            ),
        ):
            yield recorder
    finally:
        celery_app.conf.task_always_eager = previous


async def _execute(database_url: str, *statements: Any) -> None:
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            for stmt in statements:
                await conn.execute(stmt)
    finally:
        await engine.dispose()


async def set_a12(database_url: str, **values: Any) -> None:
    await _execute(database_url, update(Agent).where(Agent.code == "A12").values(**values))


async def reset_maintenance(database_url: str) -> None:
    """A12 回到 seed 的預設（停用）、清掉維運設定與診斷任務。"""
    default = AGENTS_BY_CODE["A12"]
    await _execute(
        database_url,
        update(Agent)
        .where(Agent.code == "A12")
        .values(
            status="disabled",
            token_budget=default.token_budget,
            timeout_seconds=default.timeout_seconds,
        ),
        delete(OpsSetting),
        delete(AgentTask).where(AgentTask.task_type == "diagnose"),
    )


def unique_queue() -> str:
    return f"{TEST_QUEUE_PREFIX}-{uuid.uuid4().hex[:8]}"
