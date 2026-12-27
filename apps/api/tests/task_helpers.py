"""AI 任務測試的共用輔助：假 Provider 的 worker（Celery eager）、SSE 讀取。

- `agent_worker(fake, ...)`：worker 的設定指向測試資料庫／Redis，Gateway 注入 FakeProvider，
  Celery 改 eager（`POST /ai/generate` 回應前就在同一個請求裡跑完任務）；上下文上限用環境變數
  （例如 `AI_CONTEXT_MAX_TOKENS`）調整。
- 假 Provider 腳本：`submit_step()`（產出文件）、`summary_step()`（成功後更新專案摘要）、
  `ask_step([...])`（提出釐清問題）、`contract_step(...)`（架構設計交服務合約，#52；不給服務＝
  全部由 DSL 涵蓋，程式碼階段 skipped、任務 succeeded）。
- Metadata 生成流程（#86）：需求分析成功後任務停在「確認文件閘門」；要往下跑要先
  `confirm_and_continue(owner, task_id)`（確認六份文件再 `POST /ai/tasks/{id}/continue`），
  腳本加上 `generation_steps(app_code)`（四個 DSL 階段的提交），部署用 `runtime_ok()` 的
  假 runtime（`agent_worker` 預設就會裝上）。
- `read_sse()`：直接驅動 ASGI app 讀 SSE（httpx 的 ASGITransport 會等整個回應結束，
  不適合不會結束的串流）；讀到指定事件或逾時就送 disconnect。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Callable, Iterator, MutableMapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import QaSettings
from app.services.llm_calls import SqlCallLogStore
from jb_one_agents.agents.architect.contract import SUBMIT_CONTRACT_TOOL_NAME
from jb_one_agents.agents.qa import CaseOutcome, TestCaseSpec
from jb_one_agents.agents.requirement import ASK_TOOL_NAME, SUBMIT_TOOL_NAME
from jb_one_agents.testing import sample_contract, sample_requirements
from jb_one_llm import AIGateway, RedisStateStore
from jb_one_llm.testing import (
    FakeEmbeddingProvider,
    FakeProvider,
    FakeStep,
    gateway_test_settings,
)
from jb_one_runtime.contracts import DEPLOYMENTS_PATH
from jb_one_worker.celery_app import celery_app
from jb_one_worker.deploy_runtime import DeployWorkerSettings, override_deploy_runtime
from jb_one_worker.qa_runs import override_qa_settings
from jb_one_worker.runtime import override_runtime
from jb_one_worker.settings import WorkerSettings

GENERATE = "/api/v1/ai/generate"
TICKET = "/api/v1/ai/events/ticket"
TASKS = "/api/v1/ai/tasks"

SUBMIT_INPUT_TOKENS = 1200
SUBMIT_OUTPUT_TOKENS = 3400
SUMMARY_INPUT_TOKENS = 300
SUMMARY_OUTPUT_TOKENS = 120
CONTRACT_INPUT_TOKENS = 2000
CONTRACT_OUTPUT_TOKENS = 800
GENERATION_INPUT_TOKENS = 4000
GENERATION_OUTPUT_TOKENS = 2500


def submit_step(call_id: str = "toolu_submit", **overrides: Any) -> FakeStep:
    return FakeStep.reply(
        "",
        tool_calls=[(call_id, SUBMIT_TOOL_NAME, sample_requirements(**overrides))],
        input_tokens=SUBMIT_INPUT_TOKENS,
        output_tokens=SUBMIT_OUTPUT_TOKENS,
    )


def summary_step(text: str = "專案摘要：設備借用與歸還") -> FakeStep:
    """任務成功後更新專案摘要的第二次模型呼叫（#28）。"""
    return FakeStep.reply(
        text, input_tokens=SUMMARY_INPUT_TOKENS, output_tokens=SUMMARY_OUTPUT_TOKENS
    )


def contract_step(
    *services: dict[str, Any], call_id: str = "toolu_contract", **overrides: Any
) -> FakeStep:
    """架構設計（A03）提交服務合約（#52）；沒有服務時程式碼階段 skipped。"""
    return FakeStep.reply(
        "",
        tool_calls=[(call_id, SUBMIT_CONTRACT_TOOL_NAME, sample_contract(*services, **overrides))],
        input_tokens=CONTRACT_INPUT_TOKENS,
        output_tokens=CONTRACT_OUTPUT_TOKENS,
    )


def ask_step(
    questions: list[str], call_id: str = "toolu_ask", reason: str = "範圍不明"
) -> FakeStep:
    """Requirement Agent 選擇提出釐清問題（#28）。"""
    return FakeStep.reply(
        "",
        tool_calls=[(call_id, ASK_TOOL_NAME, {"questions": questions, "reason": reason})],
        input_tokens=500,
        output_tokens=80,
    )


def automation_none_step(call_id: str = "toolu_automation_none") -> FakeStep:
    """自動化流程（A08，P6-g2 #72）判斷不需要：交空的 flows，階段 skipped。

    需求句含「每週」「報表」等自動化訊號時，`automation` 階段會呼叫一次模型；
    不在意自動化流程的測試用這一步讓它略過。
    """
    from jb_one_agents.testing import sample_automation_step

    return sample_automation_step(
        {"summary": "工時計算在程式碼服務處理，不需要 n8n 自動化流程", "flows": []},
        call_id=call_id,
    )


def generation_steps(
    app_code: str = "demo_app",
    *,
    input_tokens: int = GENERATION_INPUT_TOKENS,
    output_tokens: int = GENERATION_OUTPUT_TOKENS,
) -> list[FakeStep]:
    """Metadata 階段（#86）：A03、A05、A04、A08 各提交一段 DSL 片段（`sample_fragments`）。"""
    from jb_one_agents.agents.architect.dsl import SUBMIT_APP_SKELETON_TOOL_NAME
    from jb_one_agents.agents.database.dsl import SUBMIT_DATA_MODEL_TOOL_NAME
    from jb_one_agents.agents.ui import SUBMIT_PAGES_TOOL_NAME
    from jb_one_agents.agents.workflow import SUBMIT_APPROVALS_TOOL_NAME
    from jb_one_agents.testing import sample_fragments

    fragments = sample_fragments(app_code)
    names = {
        "app_skeleton": SUBMIT_APP_SKELETON_TOOL_NAME,
        "data_model": SUBMIT_DATA_MODEL_TOOL_NAME,
        "ui": SUBMIT_PAGES_TOOL_NAME,
        "workflow": SUBMIT_APPROVALS_TOOL_NAME,
    }
    return [
        FakeStep.reply(
            "",
            tool_calls=[(f"toolu_{stage}", name, fragments[stage])],
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )
        for stage, name in names.items()
    ]


async def confirm_and_continue(actor: Any, task_id: str) -> Any:
    """確認任務這一版的六份需求文件，再 `POST /ai/tasks/{id}/continue`（#86）。

    `actor` 要是專案 Owner（確認文件是 Owner 的權限，也能 continue）；回傳 continue 的回應。
    """
    task = await actor.get(f"{TASKS}/{task_id}")
    assert task.status_code == 200, task.text
    for document in task.json()["data"]["result"]["documents"]:
        confirmed = await actor.post(f"/api/v1/specifications/{document['id']}/confirm", {})
        assert confirmed.status_code == 200, confirmed.text
    response = await actor.post(f"{TASKS}/{task_id}/continue", {})
    assert response.status_code in (200, 202), response.text
    return response


@dataclass
class FakeRuntime:
    """假 runtime（`runtime_ok()`）：記錄呼叫；`destructive` 非空時 dry-run 回 rejected。"""

    destructive: list[dict[str, Any]] = field(default_factory=list)
    unavailable: bool = False
    requests: list[dict[str, Any]] = field(default_factory=list)

    @property
    def dry_runs(self) -> list[dict[str, Any]]:
        return [r for r in self.requests if r.get("dry_run")]

    @property
    def deploys(self) -> list[dict[str, Any]]:
        return [r for r in self.requests if not r.get("dry_run")]

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == DEPLOYMENTS_PATH
        body = json.loads(request.content)
        self.requests.append(body)
        if self.unavailable:
            return httpx.Response(503, json={"error": {"code": "RUNTIME_UNAVAILABLE"}})
        dry_run = bool(body.get("dry_run"))
        status = "rejected" if self.destructive else "planned" if dry_run else "applied"
        return httpx.Response(
            200,
            json={
                "data": {
                    "status": status,
                    "app_version_id": body["app_version_id"],
                    "from_app_version_id": None,
                    "is_rollback": False,
                    "operations": [],
                    "destructive": self.destructive,
                    "retained": [],
                    "applied_at": None if dry_run or status == "rejected" else _now(),
                }
            },
        )


def _now() -> str:
    return datetime.now(UTC).isoformat()


@contextmanager
def runtime_ok(
    database_url: str,
    redis_url: str,
    *,
    destructive: list[dict[str, Any]] | None = None,
    unavailable: bool = False,
) -> Iterator[FakeRuntime]:
    """把 worker 呼叫 runtime 內部介面的 HTTP 換成假的：dry-run 回 planned、正式部署回 applied。

    `destructive`：給了就讓 dry-run 回 rejected（含這些破壞性變更）；`unavailable`：回 503。
    """
    fake = FakeRuntime(destructive=list(destructive or []), unavailable=unavailable)
    settings = DeployWorkerSettings(
        database_url=database_url,
        redis_url=redis_url,
        runtime_internal_secret=SecretStr("test-internal-secret-" + "x" * 16),
    )

    def client_factory() -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.MockTransport(fake.handle), base_url="http://runtime.test"
        )

    with override_deploy_runtime(settings=settings, client_factory=client_factory):
        yield fake


@contextmanager
def agent_worker(
    fake: FakeProvider,
    *,
    database_url: str,
    redis_url: str,
    attachment_root: Path,
    max_concurrent_tasks: int = 10,
    task_key_prefix: str | None = None,
    deploy_runtime: bool = True,
    embedding_provider: FakeEmbeddingProvider | None = None,
    worker_settings: dict[str, Any] | None = None,
    qa_outcome: Callable[[TestCaseSpec], CaseOutcome] | None = None,
    **gateway_settings: object,
) -> Iterator[FakeRuntime]:
    """worker 環境。`deploy_runtime`（預設開）同時裝上假 runtime（`runtime_ok()`）並回傳它。

    測試階段（P5-b1 #75）：QA 不呼叫假 runtime，每個平台產生的案例由 `qa_outcome(spec)` 決定結果
    （預設全部通過）；QA 本身的行為在 `test_qa_runs.py`、`test_runtime_qa.py` 用真的 runtime 測。

    `embedding_provider`：知識庫檢索用的假 embedding Provider（#64；沒給＝Gateway 沒設定
    embedding，Agent 的檢索會失敗並略過）。`worker_settings`：額外的 worker 設定
    （例如 `knowledge_root`、`knowledge_agent_min_score`）。
    """

    def gateway_factory(factory: async_sessionmaker[AsyncSession], redis: Redis) -> AIGateway:
        extra: dict[str, object] = {}
        if embedding_provider is not None:
            extra["voyage_api_key"] = "pa-test-not-real"
        settings = gateway_test_settings(
            anthropic_api_key="sk-ant-test-not-real",
            ai_redis_key_prefix=f"jb-one-test:ai:{uuid.uuid4().hex}",
            **extra,
            **gateway_settings,
        )
        return AIGateway(
            settings,
            state=RedisStateStore(redis),
            call_log=SqlCallLogStore(factory),
            providers=[fake],
            embedding_providers=[] if embedding_provider is None else [embedding_provider],
        )

    settings = WorkerSettings(
        database_url=database_url,
        redis_url=redis_url,
        attachment_root=str(attachment_root),
        ai_max_concurrent_tasks=max_concurrent_tasks,
        # 每個測試用自己的併發名額集合，互不影響
        task_redis_key_prefix=task_key_prefix or f"jb-one-test:tasks:{uuid.uuid4().hex}",
        **(worker_settings or {}),
    )
    previous = celery_app.conf.task_always_eager
    celery_app.conf.task_always_eager = True
    try:
        with ExitStack() as stack:
            stack.enter_context(
                override_runtime(settings=settings, gateway_factory=gateway_factory)
            )
            decide = qa_outcome or (lambda _spec: CaseOutcome("passed"))

            async def qa_case(spec: TestCaseSpec) -> CaseOutcome:
                return decide(spec)

            stack.enter_context(
                override_qa_settings(
                    QaSettings(qa_log_root=str(attachment_root / "qa-logs")),
                    case_executor=qa_case,
                )
            )
            if deploy_runtime:
                runtime = stack.enter_context(runtime_ok(database_url, redis_url))
            else:
                runtime = FakeRuntime()
            yield runtime
    finally:
        celery_app.conf.task_always_eager = previous


def capture_app(
    holder: list[FastAPI], then: Callable[[FastAPI], None] | None = None
) -> Callable[[FastAPI], None]:
    def configure(app: FastAPI) -> None:
        holder.append(app)
        if then is not None:
            then(app)

    return configure


# ---- SSE ----


@dataclass
class SseEvent:
    id: int | None
    event: str
    data: dict[str, Any]


def parse_sse(text: str) -> list[SseEvent]:
    events: list[SseEvent] = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        fields: dict[str, str] = {}
        for line in block.split("\n"):
            if not line or line.startswith(":"):
                continue
            name, _, value = line.partition(":")
            fields[name] = value.removeprefix(" ")
        if "event" not in fields:
            continue
        events.append(
            SseEvent(
                id=int(fields["id"]) if fields.get("id", "").isdigit() else None,
                event=fields["event"],
                data=json.loads(fields.get("data") or "{}"),
            )
        )
    return events


@dataclass
class SseStream:
    """一條進行中的 SSE 連線（`open_sse` 建立）。"""

    status: int | None = None
    headers: dict[str, str] = field(default_factory=dict)
    buffer: str = ""
    started: asyncio.Event = field(default_factory=asyncio.Event)
    first_chunk: asyncio.Event = field(default_factory=asyncio.Event)
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    finished: bool = False
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None

    @property
    def events(self) -> list[SseEvent]:
        return parse_sse(self.buffer)

    async def wait_for(
        self, predicate: Callable[[list[SseEvent]], bool], seconds: float = 15.0
    ) -> list[SseEvent]:
        async def loop() -> list[SseEvent]:
            while True:
                events = self.events
                if predicate(events) or self.finished:
                    return events
                self.changed.clear()
                await self.changed.wait()

        return await asyncio.wait_for(loop(), seconds)

    async def close(self) -> None:
        self.stop.set()
        if self.task is not None:
            try:
                await asyncio.wait_for(self.task, 5)
            except TimeoutError:
                self.task.cancel()


async def open_sse(app: FastAPI, url: str, headers: dict[str, str] | None = None) -> SseStream:
    parts = urlsplit(url)
    stream = SseStream()
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": parts.path,
        "raw_path": parts.path.encode(),
        "query_string": parts.query.encode(),
        "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
        "state": {},
    }
    sent_request = False

    async def receive() -> dict[str, Any]:
        nonlocal sent_request
        if not sent_request:
            sent_request = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await stream.stop.wait()
        return {"type": "http.disconnect"}

    async def send(message: MutableMapping[str, Any]) -> None:
        if message["type"] == "http.response.start":
            stream.status = message["status"]
            stream.headers = {k.decode(): v.decode() for k, v in message.get("headers", [])}
            stream.started.set()
        elif message["type"] == "http.response.body":
            body = message.get("body", b"")
            if body:
                stream.buffer += body.decode()
                stream.first_chunk.set()
            if not message.get("more_body", False):
                stream.finished = True
                stream.first_chunk.set()
            stream.changed.set()

    async def run() -> None:
        try:
            await app(scope, receive, send)
        finally:
            stream.finished = True
            stream.first_chunk.set()
            stream.changed.set()

    stream.task = asyncio.create_task(run())
    await asyncio.wait_for(stream.first_chunk.wait(), 10)
    return stream
