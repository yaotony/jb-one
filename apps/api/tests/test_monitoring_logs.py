"""結構化日誌（#45）：從一個 Request ID 追到 worker 執行 Agent 的日誌。

POST /ai/generate 帶 `X-Request-ID`，Celery eager 在同一個請求裡跑完 Requirement Agent；
api 的存取日誌與 worker 的階段日誌都是 JSON，且帶同一個 request_id，worker 的日誌另帶
task_id（Agent 任務）與 agent_code。
"""

from __future__ import annotations

import io
import json
import logging
from pathlib import Path
from typing import Any

import pytest
from prometheus_client import REGISTRY

from app.core.permissions import GENERAL_USER
from jb_one_llm.testing import FakeProvider
from jb_one_worker.tasks import RUN_AGENT_TASK
from tests.conftest import ClientFactory
from tests.project_helpers import create_department, create_user_in, make_project, sign_in
from tests.task_helpers import (
    GENERATE,
    TASKS,
    agent_worker,
    contract_step,
    generation_steps,
    submit_step,
    summary_step,
)

pytestmark = pytest.mark.integration

REQUEST_ID = "req-trace-monitoring-45"


def _json_lines(text: str) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("{"):
            entries.append(json.loads(line))
    return entries


async def test_request_id_traces_from_api_to_worker_logs(
    migrated_database: str,
    redis_url: str,
    make_auth_client: ClientFactory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    succeeded = {"task": RUN_AGENT_TASK, "state": "succeeded"}
    before = REGISTRY.get_sample_value("jb_one_celery_tasks_total", succeeded) or 0.0
    stream = io.StringIO()
    # create_app 設定日誌時才取 sys.stdout，所以先換掉再建 app
    monkeypatch.setattr("sys.stdout", stream)
    department = await create_department(migrated_database)
    try:
        async with make_auth_client(attachment_root=str(tmp_path)) as client:
            owner = await sign_in(
                client, await create_user_in(migrated_database, department, GENERAL_USER)
            )
            project = await make_project(owner, "監控日誌專案")
            fake = FakeProvider(
                [submit_step(), summary_step(), *generation_steps(), contract_step()]
            )
            with agent_worker(
                fake, database_url=migrated_database, redis_url=redis_url, attachment_root=tmp_path
            ):
                response = await client.post(
                    GENERATE,
                    headers={**owner.headers, "X-Request-ID": REQUEST_ID},
                    json={"project_id": str(project["id"]), "request": "幫我建一套設備管理系統"},
                )
                # 需求分析後停在確認文件閘門（#86）：確認文件並 continue（同一個 request id）
                headers = {**owner.headers, "X-Request-ID": REQUEST_ID}
                gate = response.json()["data"]["task"]
                for document in gate["result"]["documents"]:
                    confirmed = await client.post(
                        f"/api/v1/specifications/{document['id']}/confirm", headers=headers, json={}
                    )
                    assert confirmed.status_code == 200, confirmed.text
                continued = await client.post(
                    f"{TASKS}/{gate['id']}/continue", headers=headers, json={}
                )
                assert continued.status_code == 202, continued.text
                task_response = await client.get(f"{TASKS}/{gate['id']}", headers=owner.headers)
    finally:
        logging.getLogger().handlers = []

    assert response.status_code == 202, response.text
    task = task_response.json()["data"]
    assert task["status"] == "succeeded"
    # 真正的 Agent 任務（eager；送出需求與 continue 各一次）也記到 Celery 指標
    assert REGISTRY.get_sample_value("jb_one_celery_tasks_total", succeeded) == before + 2
    entries = [e for e in _json_lines(stream.getvalue()) if e.get("request_id") == REQUEST_ID]

    access = [e for e in entries if e["event"] == "http_request"]
    assert access and access[0]["path"] == GENERATE and access[0]["status_code"] == 202

    finished = [e for e in entries if e["event"] == "agent_stage_finished"]
    # 需求分析（A02）、四個 DSL 階段與發布（#86）、自動化流程（A08，P6-g2 #72）、
    # 架構設計的服務合約（A03，#52）、測試（A09，P5-b1 #75）都帶同一個 request_id
    assert [e["stage"] for e in finished] == [
        "requirement",
        "app_skeleton",
        "data_model",
        "ui",
        "workflow",
        "app_release",
        "automation",
        "architecture",
        "testing",
    ]
    stage = finished[0]
    assert stage["task_id"] == task["id"]
    # 父任務是 Orchestrator（A01），需求階段由 Requirement Agent（A02）執行
    assert stage["agent_code"] == "A02"
    assert stage["stage_task_id"] == task["children"][0]["id"]
    assert stage["stage"] == "requirement"
    assert stage["status"] == "succeeded"
    assert stage["celery_task_id"]
    assert stage["level"] == "info"
    assert {"timestamp", "logger"} <= stage.keys()
