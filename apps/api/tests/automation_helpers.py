"""自動化流程測試（#62）的共用輔助：假 n8n REST API、測試世界（Project＋owner＋成員）、簽章回報。

- `FakeN8nApi`：測試內的 FastAPI app（經 ASGITransport，`base_url="http://n8n:5678"`，掛在
  `app.state.n8n_client`）。驗 `X-N8N-API-KEY`、記下每個請求的 body；`fail` 指定某一步回哪個狀態碼、
  `down=True` 模擬連不上；PUT 不存在的 workflow 回 404。
- `flow_world`：IT Admin、Project owner（一般使用者）、一般成員、非成員，以及 owner 建立的 Project。
- `send_report`：用 `N8N_WEBHOOK_SECRET` 簽章後送 `POST /automation/runs/report`。
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.database import create_engine, create_session_factory
from app.core.permissions import GENERAL_USER, IT_ADMIN
from app.services import events
from app.services.automation_flows import FLOW_ID_PLACEHOLDER, SECRET_PLACEHOLDER
from app.services.event_delivery import SIGNATURE_HEADER, TIMESTAMP_HEADER, sign
from tests.conftest import ClientFactory
from tests.outbox_helpers import SECRET
from tests.project_helpers import (
    Actor,
    add_member,
    create_department,
    create_user_in,
    make_project,
    sign_in,
)

API_KEY = "test-n8n-api-key-0123456789"
N8N_BASE_URL = "http://n8n:5678"
FLOWS = "/api/v1/automation-flows"
CATALOG = "/api/v1/automation/catalog"
REPORT = "/api/v1/automation/runs/report"
WEBHOOK = "n8n-nodes-base.webhook"
EVENT_TRIGGER = "n8n-nodes-jb-one.jbOneEventTrigger"


def project_flows(project_id: str) -> str:
    return f"/api/v1/projects/{project_id}/automation-flows"


def rerun_url(run_id: str) -> str:
    return f"/api/v1/automation/runs/{run_id}/rerun"


def definition(*extra: dict[str, Any], trigger: str = WEBHOOK) -> dict[str, Any]:
    """合法的定義：一個觸發節點＋一個驗章 Code 節點（含兩個佔位字串）＋任意額外節點。"""
    return {
        "nodes": [
            {
                "name": "收事件",
                "type": trigger,
                "typeVersion": 2,
                "position": [100, 200],
                "parameters": {"path": "anything", "httpMethod": "GET"},
                "credentials": {"httpHeaderAuth": {"id": "1", "name": "不該送出"}},
            },
            {
                "name": "驗章",
                "type": "n8n-nodes-base.code",
                "parameters": {
                    "jsCode": f"const secret = '{SECRET_PLACEHOLDER}';\n"
                    f"const flow = '{FLOW_ID_PLACEHOLDER}';"
                },
                "pinData": {"x": 1},
            },
            *extra,
        ],
        "connections": {"收事件": {"main": [[{"node": "驗章", "type": "main", "index": 0}]]}},
        "settings": {"timezone": "Asia/Taipei", "callerPolicy": "any"},
        "pinData": {"收事件": []},
    }


@dataclass
class FakeN8nApi:
    api_key: str = API_KEY
    workflows: dict[str, dict[str, Any]] = field(default_factory=dict)
    active: set[str] = field(default_factory=set)
    calls: list[dict[str, Any]] = field(default_factory=list)
    fail: dict[str, int] = field(default_factory=dict)
    down: bool = False
    counter: int = 0

    def steps(self) -> list[str]:
        return [call["step"] for call in self.calls]

    def bodies(self, step: str) -> list[dict[str, Any]]:
        return [call["body"] for call in self.calls if call["step"] == step]

    def app(self) -> FastAPI:
        app = FastAPI()
        fake = self

        async def record(request: Request, step: str) -> JSONResponse | None:
            raw = await request.body()
            fake.calls.append(
                {
                    "step": step,
                    "path": request.url.path,
                    "headers": {k.lower(): v for k, v in request.headers.items()},
                    "body": json.loads(raw) if raw else None,
                }
            )
            if request.headers.get("x-n8n-api-key") != fake.api_key:
                return JSONResponse({"message": "unauthorized"}, status_code=401)
            if step in fake.fail:
                return JSONResponse(
                    {"message": f"fake {step} failure"}, status_code=fake.fail[step]
                )
            return None

        def missing() -> JSONResponse:
            return JSONResponse({"message": "Not Found"}, status_code=404)

        @app.post("/api/v1/workflows")
        async def create(request: Request) -> JSONResponse:
            if (error := await record(request, "create")) is not None:
                return error
            fake.counter += 1
            workflow_id = f"wf{fake.counter}"
            fake.workflows[workflow_id] = fake.calls[-1]["body"]
            return JSONResponse({"id": workflow_id, **fake.calls[-1]["body"]})

        @app.put("/api/v1/workflows/{workflow_id}")
        async def put(request: Request, workflow_id: str) -> JSONResponse:
            if (error := await record(request, "update")) is not None:
                return error
            if workflow_id not in fake.workflows:
                return missing()
            fake.workflows[workflow_id] = fake.calls[-1]["body"]
            return JSONResponse({"id": workflow_id})

        @app.post("/api/v1/workflows/{workflow_id}/activate")
        async def activate(request: Request, workflow_id: str) -> JSONResponse:
            if (error := await record(request, "activate")) is not None:
                return error
            if workflow_id not in fake.workflows:
                return missing()
            fake.active.add(workflow_id)
            return JSONResponse({"id": workflow_id, "active": True})

        @app.post("/api/v1/workflows/{workflow_id}/deactivate")
        async def deactivate(request: Request, workflow_id: str) -> JSONResponse:
            if (error := await record(request, "deactivate")) is not None:
                return error
            if workflow_id not in fake.workflows:
                return missing()
            fake.active.discard(workflow_id)
            return JSONResponse({"id": workflow_id, "active": False})

        @app.delete("/api/v1/workflows/{workflow_id}")
        async def remove(request: Request, workflow_id: str) -> JSONResponse:
            if (error := await record(request, "delete")) is not None:
                return error
            if fake.workflows.pop(workflow_id, None) is None:
                return missing()
            fake.active.discard(workflow_id)
            return JSONResponse({"id": workflow_id})

        return app

    def client(self) -> httpx.AsyncClient:
        asgi = httpx.ASGITransport(app=self.app())
        fake = self

        class _Transport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                if fake.down:
                    raise httpx.ConnectError("connection refused", request=request)
                return await asgi.handle_async_request(request)

        return httpx.AsyncClient(transport=_Transport(), base_url=N8N_BASE_URL)


@dataclass
class FlowWorld:
    database_url: str
    app: FastAPI
    client: httpx.AsyncClient
    n8n: FakeN8nApi
    factory: async_sessionmaker[AsyncSession]
    admin: Actor
    owner: Actor
    member: Actor
    outsider: Actor
    project: dict[str, Any]
    department_id: uuid.UUID

    @property
    def project_id(self) -> str:
        return str(self.project["id"])

    async def create_flow(
        self, actor: Actor | None = None, *, expect: int = 201, **overrides: Any
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "name": f"流程 {uuid.uuid4().hex[:8]}",
            "trigger_event_type": events.SPECIFICATION_CONFIRMED,
            "definition": definition(),
        }
        body.update(overrides)
        project_id = body.pop("project_id", self.project_id)
        response = await (actor or self.admin).post(project_flows(project_id), body)
        assert response.status_code == expect, response.text
        data: dict[str, Any] = response.json().get("data") or response.json()
        return data

    async def activate(self, flow_id: str, actor: Actor | None = None) -> httpx.Response:
        return await (actor or self.admin).post(f"{FLOWS}/{flow_id}/activate", {})

    async def active_flow(self, **overrides: Any) -> dict[str, Any]:
        flow = await self.create_flow(**overrides)
        response = await self.activate(flow["id"])
        assert response.status_code == 200, response.text
        data: dict[str, Any] = response.json()["data"]
        return data

    async def emit_copy(self, flow_id: str, event_type: str | None = None) -> uuid.UUID:
        """直接寫一筆送給這條流程的副本事件（模擬分送結果），回傳事件 ID。"""
        async with self.factory() as session:
            event = await events.emit_event(
                session,
                event_type or events.SPECIFICATION_CONFIRMED,
                project_id=uuid.UUID(self.project_id),
                actor_user_id=self.owner.id,
                target_flow_id=uuid.UUID(flow_id),
                data={"specification": {"id": str(uuid.uuid4())}, "flow_id": flow_id},
            )
            await session.commit()
            return event.id

    async def failed_run(self, flow_id: str) -> dict[str, Any]:
        event_id = await self.emit_copy(flow_id)
        response = await send_report(
            self.client,
            {
                "flow_id": flow_id,
                "event_id": str(event_id),
                "n8n_execution_id": f"ex-{uuid.uuid4().hex[:10]}",
                "status": "failed",
                "error": "寄信失敗",
            },
        )
        assert response.status_code == 200, response.text
        data: dict[str, Any] = response.json()["data"]
        return {**data, "event_id": str(event_id)}


async def send_report(
    client: httpx.AsyncClient,
    body: dict[str, Any],
    *,
    secret: str = SECRET,
    timestamp: str | None = None,
    signature: str | None = None,
) -> httpx.Response:
    raw = json.dumps(body, default=str, ensure_ascii=False).encode("utf-8")
    sent = timestamp or str(int(time.time()))
    headers = {"Content-Type": "application/json", TIMESTAMP_HEADER: sent}
    headers[SIGNATURE_HEADER] = signature if signature is not None else sign(secret, sent, raw)
    if signature == "":
        headers.pop(SIGNATURE_HEADER)
    return await client.post(REPORT, content=raw, headers=headers)


@asynccontextmanager
async def flow_world(
    database_url: str, make_auth_client: ClientFactory, **overrides: Any
) -> AsyncIterator[FlowWorld]:
    fake = FakeN8nApi()
    captured: dict[str, FastAPI] = {}

    def configure(app: FastAPI) -> None:
        app.state.n8n_client = fake.client()
        captured["app"] = app

    settings: dict[str, Any] = {"n8n_api_key": API_KEY, "n8n_webhook_secret": SECRET}
    settings.update(overrides)
    department_id = await create_department(database_url)
    engine = create_engine(database_url)
    factory = create_session_factory(engine)
    try:
        async with make_auth_client(configure=configure, **settings) as client:
            admin = await sign_in(
                client, await create_user_in(database_url, department_id, IT_ADMIN)
            )
            owner = await sign_in(
                client, await create_user_in(database_url, department_id, GENERAL_USER)
            )
            member = await sign_in(
                client, await create_user_in(database_url, department_id, GENERAL_USER)
            )
            outsider = await sign_in(
                client, await create_user_in(database_url, department_id, GENERAL_USER)
            )
            project = await make_project(owner, f"自動化專案 {uuid.uuid4().hex[:6]}")
            response = await add_member(owner, str(project["id"]), member.account)
            assert response.status_code == 201, response.text
            yield FlowWorld(
                database_url=database_url,
                app=captured["app"],
                client=client,
                n8n=fake,
                factory=factory,
                admin=admin,
                owner=owner,
                member=member,
                outsider=outsider,
                project=project,
                department_id=department_id,
            )
    finally:
        await engine.dispose()
