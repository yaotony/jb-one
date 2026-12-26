"""Requirement Agent 接知識庫（P6-g1，#64）：假 Provider 腳本＋`FakeEmbeddingProvider`。

連真的 PostgreSQL（pgvector）／Redis；對話模型與 embedding 都是假的，Celery eager。
知識文件由資訊中心經上傳 API 建立（eager 處理切段與 embedding），再由一般使用者發起任務：
- 有命中：產出五份文件末尾有「## 引用來源」，`structured.citations`、執行日誌帶文件 ID；
- 無命中：沒有引用區塊、`citations` 為空；
- 純問答：有命中附來源，查不到回「知識庫沒有相關文件」；之後的 Metadata、發布、架構設計與程式碼
  階段全部 skipped，不停在確認文件閘門；
- 檢索失敗（Gateway 沒設定 embedding）：任務照常成功（確認文件並 continue 後跑完生成，#86）；
- 範圍：發起者看不到的部門文件不會出現；命中累加 `hit_count`。

共用測試資料庫可能殘留其他測試的知識文件，所以每個測試的文件與查詢句都帶一個唯一英數字標籤。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.permissions import GENERAL_USER, IT_ADMIN
from app.models import AgentExecution, AgentTask, LlmCall, Specification
from jb_one_agents.orchestrator import STAGES
from jb_one_llm.testing import FakeEmbeddingProvider, FakeProvider, FakeStep
from tests.conftest import ClientFactory
from tests.knowledge_helpers import DOCUMENTS
from tests.project_helpers import (
    Actor,
    create_department,
    create_user_in,
    make_project,
    sign_in,
)
from tests.task_helpers import (
    GENERATE,
    TASKS,
    agent_worker,
    capture_app,
    confirm_and_continue,
    contract_step,
    generation_steps,
    submit_step,
    summary_step,
)

pytestmark = pytest.mark.integration

ANSWER_TOOL = "answer_question"
# 本機相似度：相關句約 0.25～0.45、不相關句 < 0.1（見 `deterministic_embedding`）
MIN_SCORE = 0.15
NOT_FOUND = "知識庫沒有相關文件"
SECTION = "## 引用來源"


@dataclass
class World:
    database_url: str
    redis_url: str
    root: Path
    admin: Actor
    user_a: Actor  # 部門 A，任務發起者
    user_b: Actor  # 部門 B
    project_a: dict[str, Any]
    project_b: dict[str, Any]
    embedding: FakeEmbeddingProvider
    dept_a: uuid.UUID
    dept_b: uuid.UUID
    uploaded: list[str] = field(default_factory=list)

    def worker(self, fake: FakeProvider, *, embedding: bool = True, **settings: Any) -> Any:
        return agent_worker(
            fake,
            database_url=self.database_url,
            redis_url=self.redis_url,
            attachment_root=self.root,
            embedding_provider=self.embedding if embedding else None,
            worker_settings={
                "knowledge_root": str(self.root / "knowledge"),
                "knowledge_agent_min_score": MIN_SCORE,
                **settings,
            },
        )

    async def upload(self, title: str, text: str, department_id: uuid.UUID | None = None) -> str:
        response = await self.admin.client.post(
            DOCUMENTS,
            headers=self.admin.headers,
            files={"file": ("doc.md", text.encode(), "text/markdown")},
            data={
                "title": title,
                "classification": "internal",
                "department_id": "" if department_id is None else str(department_id),
            },
        )
        assert response.status_code == 201, response.text
        data = response.json()["data"]
        assert data["processing_status"] == "ready", data
        self.uploaded.append(str(data["id"]))
        return str(data["id"])

    async def generate(self, actor: Actor, project: dict[str, Any], request: str) -> dict[str, Any]:
        response = await actor.post(
            GENERATE, {"project_id": str(project["id"]), "request": request}
        )
        assert response.status_code == 202, response.text
        data: dict[str, Any] = response.json()["data"]
        return data

    async def continue_generation(self, actor: Actor, data: dict[str, Any]) -> dict[str, Any]:
        """需求分析後停在確認文件閘門（#86）：確認文件並 continue，回傳跑完後的任務。

        要在 `worker()` 裡呼叫，腳本要接上 `generation_steps()` 與 `contract_step()`。
        """
        assert data["task"]["status"] == "waiting_user", data["task"]
        assert data["task"]["result"]["waiting_reason"] == "confirm_documents"
        await confirm_and_continue(actor, data["task_id"])
        response = await actor.get(f"{TASKS}/{data['task_id']}")
        assert response.status_code == 200, response.text
        task: dict[str, Any] = response.json()["data"]
        return task

    async def logs(self, actor: Actor, task_id: str) -> list[dict[str, Any]]:
        response = await actor.get(f"{TASKS}/{task_id}/logs")
        assert response.status_code == 200, response.text
        logs: list[dict[str, Any]] = response.json()["data"]
        return logs

    async def hit_count(self, document_id: str) -> int:
        response = await self.admin.get(f"{DOCUMENTS}/{document_id}")
        assert response.status_code == 200, response.text
        return int(response.json()["data"]["hit_count"])

    async def rows(self, stmt: Any) -> list[Any]:
        engine = create_async_engine(self.database_url)
        try:
            async with engine.connect() as conn:
                return list((await conn.execute(stmt)).all())
        finally:
            await engine.dispose()

    async def documents_of(self, conversation_id: str) -> dict[str, Any]:
        engine = create_async_engine(self.database_url)
        try:
            async with engine.connect() as conn:
                rows = (
                    await conn.execute(
                        select(
                            Specification.document_type,
                            Specification.content,
                            Specification.structured,
                        ).where(Specification.conversation_id == uuid.UUID(conversation_id))
                    )
                ).all()
        finally:
            await engine.dispose()
        return {row.document_type: row for row in rows}

    async def messages(self, actor: Actor, conversation_id: str) -> list[dict[str, Any]]:
        response = await actor.get(f"/api/v1/conversations/{conversation_id}/messages")
        assert response.status_code == 200, response.text
        messages: list[dict[str, Any]] = response.json()["data"]
        return messages


@pytest.fixture
async def world(
    migrated_database: str, redis_url: str, make_auth_client: ClientFactory, tmp_path: Path
) -> AsyncIterator[World]:
    db = migrated_database
    dept_a = await create_department(db)
    dept_b = await create_department(db)
    fake_embedding = FakeEmbeddingProvider()
    apps: list[FastAPI] = []

    def configure(app: FastAPI) -> None:
        app.state.ai_gateway.set_embedding_provider(fake_embedding)

    async with make_auth_client(
        configure=capture_app(apps, configure),
        attachment_root=str(tmp_path),
        knowledge_root=str(tmp_path / "knowledge"),
    ) as client:
        admin = await sign_in(client, await create_user_in(db, dept_a, IT_ADMIN))
        user_a = await sign_in(client, await create_user_in(db, dept_a, GENERAL_USER))
        user_b = await sign_in(client, await create_user_in(db, dept_b, GENERAL_USER))
        project_a = await make_project(user_a, "出差系統專案")
        project_b = await make_project(user_b, "B 部門專案")
        world = World(
            db,
            redis_url,
            tmp_path,
            admin,
            user_a,
            user_b,
            project_a,
            project_b,
            fake_embedding,
            dept_a,
            dept_b,
        )
        try:
            yield world
        finally:
            # 共用測試資料庫：把這個測試上傳的知識文件軟刪除（連同向量），不影響其他測試的檢索結果
            for document_id in world.uploaded:
                await admin.delete(f"{DOCUMENTS}/{document_id}")


def _tag() -> str:
    return f"tg{uuid.uuid4().hex[:8]}"


def _loud(tag: str) -> str:
    """重複標籤：讓這個測試的文件與查詢句的相似度遠高於殘留的其他文件（特徵權重會累加）。"""
    return " ".join([tag] * 5)


def _travel_text(tag: str) -> str:
    return (
        f"{_loud(tag)} 差旅規定：出差住宿每晚上限 2500 元，交通費實報實銷，"
        "出差前要填寫申請單並經主管核准。"
    )


def _user_prompt(fake: FakeProvider, index: int = 0) -> str:
    content = fake.requests[index].messages[0].content
    return content if isinstance(content, str) else str(content)


def _knowledge_entries(execution: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        e
        for e in execution["log"]
        if e.get("type") == "tool" and e.get("tool") == "knowledge_search"
    ]


def answer_step(
    *, answerable: bool = True, answer: str = "", cited: list[str] | None = None
) -> FakeStep:
    return FakeStep.reply(
        "",
        tool_calls=[
            (
                "toolu_answer",
                ANSWER_TOOL,
                {"answerable": answerable, "answer": answer, "cited_sources": cited or []},
            )
        ],
        input_tokens=600,
        output_tokens=200,
    )


# ---- (a) 有命中 ----


async def test_hit_adds_citation_section_citations_and_log(world: World) -> None:
    tag = _tag()
    title = f"差旅規定 {tag}"
    fake = FakeProvider(
        [submit_step(cited_sources=["K1"]), summary_step(), *generation_steps(), contract_step()]
    )
    with world.worker(fake):
        document_id = await world.upload(title, _travel_text(tag))
        before = await world.hit_count(document_id)
        data = await world.generate(
            world.user_a,
            world.project_a,
            f"{_loud(tag)} 幫我建出差申請系統，住宿上限依公司差旅規定",
        )
        after = await world.hit_count(document_id)
        task = await world.continue_generation(world.user_a, data)

    assert task["status"] == "succeeded", task
    # prompt：來源編號＋標題＋段落，並明說不要捏造
    prompt = _user_prompt(fake)
    assert "## 知識庫檢索結果" in prompt and f"[K1] {title}" in prompt and document_id in prompt
    assert "2500" in prompt and "不要捏造來源" in prompt

    docs = await world.documents_of(data["conversation_id"])
    for doc_type in ("prd", "srs", "user_stories", "acceptance_criteria", "business_rules"):
        content = docs[doc_type].content
        assert content is not None and content.rstrip().splitlines()[-1].startswith("- [K1]")
        assert SECTION in content
        assert f"{title}（段落 1，文件 ID `{document_id}`）" in content
    citations = docs["structured"].structured["citations"]
    assert len(citations) == 1
    assert citations[0]["document_id"] == document_id and citations[0]["title"] == title
    assert citations[0]["chunk_id"]

    # 執行日誌：文件 ID、段落 ID、分數；不含段落全文
    executions = await world.logs(world.user_a, data["task_id"])
    [execution] = [e for e in executions if e["stage"] == "requirement"]
    [entry] = _knowledge_entries(execution)
    hit = next(h for h in entry["hits"] if h["document_id"] == document_id)
    assert hit["chunk_id"] == citations[0]["chunk_id"] and hit["title"] == title
    assert 0.15 < hit["score"] <= 1
    assert "2500" not in str(execution["log"])
    summary = next(k for k in execution["knowledge"] if k["document_id"] == document_id)
    assert summary["title"] == title and summary["score"] == hit["score"]

    # 檢索的 embedding 呼叫可追溯到任務、Agent 與發起者
    child_id = uuid.UUID(
        next(c["id"] for c in data["task"]["children"] if c["stage"] == "requirement")
    )
    calls = await world.rows(
        select(LlmCall.agent_code, LlmCall.user_id, LlmCall.call_type).where(
            LlmCall.task_id == child_id, LlmCall.call_type == "embedding"
        )
    )
    assert [(c.agent_code, c.user_id) for c in calls] == [("A02", world.user_a.id)]
    # (f) 命中累加
    assert after == before + 1


# ---- (b) 無命中 ----


async def test_no_hit_has_no_citation_section_and_ignores_made_up_sources(world: World) -> None:
    tag = _tag()
    title = f"差旅規定 {tag}"
    # 模型亂填來源編號（沒有檢索結果）：一律丟棄，不捏造
    fake = FakeProvider(
        [
            submit_step(cited_sources=["K1", "K9"]),
            summary_step(),
            *generation_steps(),
            contract_step(),
        ]
    )
    with world.worker(fake):
        document_id = await world.upload(title, _travel_text(tag))
        data = await world.generate(
            world.user_a, world.project_a, f"build a weather log system {_tag()}"
        )
        hits = await world.hit_count(document_id)
        task = await world.continue_generation(world.user_a, data)

    assert task["status"] == "succeeded"
    assert "## 知識庫檢索結果" not in _user_prompt(fake)
    docs = await world.documents_of(data["conversation_id"])
    for doc_type in ("prd", "srs", "user_stories", "acceptance_criteria", "business_rules"):
        assert SECTION not in (docs[doc_type].content or "")
    assert docs["structured"].structured["citations"] == []
    [execution] = [
        e for e in await world.logs(world.user_a, data["task_id"]) if e["stage"] == "requirement"
    ]
    [entry] = _knowledge_entries(execution)
    assert entry["hits"] == [] and execution["knowledge"] == []
    assert any(e.get("reason") == "invalid_citation" for e in execution["log"])
    assert hits == 0


async def test_model_written_citation_section_is_replaced_by_verified_one(world: World) -> None:
    """模型自己在文件末尾寫的「## 引用來源」不採用：沒命中就移除、有命中就換成依檢索結果產生的。"""
    fake = FakeProvider(
        [
            submit_step(prd="# PRD\n\n內容\n\n## 引用來源\n\n- 公司內部規定第 99 條\n"),
            summary_step(),
            contract_step(),
        ]
    )
    with world.worker(fake):
        data = await world.generate(world.user_a, world.project_a, "幫我建一個設備借用系統")
    docs = await world.documents_of(data["conversation_id"])
    assert docs["prd"].content is not None and SECTION not in docs["prd"].content
    assert "第 99 條" not in docs["prd"].content


# ---- (c) 純問答 ----


async def test_pure_question_answers_from_knowledge_with_sources(world: World) -> None:
    tag = _tag()
    title = f"差旅規定 {tag}"
    fake = FakeProvider([answer_step(answer="出差住宿每晚上限 2500 元 [K1]。", cited=["K1"])])
    with world.worker(fake):
        document_id = await world.upload(title, _travel_text(tag))
        data = await world.generate(
            world.user_a, world.project_a, f"{_loud(tag)} 公司差旅規定住宿上限是多少"
        )

    assert data["task"]["status"] == "succeeded"
    assert data["task"]["result"]["mode"] == "qa" and data["task"]["result"]["answered"] is True
    assert [d["document_id"] for d in data["task"]["result"]["citations"]] == [document_id]
    assert await world.documents_of(data["conversation_id"]) == {}  # 純問答不產文件
    assert len(fake.requests) == 1  # 沒有更新專案摘要的第二次呼叫
    reply = (await world.messages(world.user_a, data["conversation_id"]))[-1]
    assert reply["role"] == "agent"
    assert "2500" in reply["content"] and SECTION in reply["content"]
    assert f"{title}（段落 1，文件 ID `{document_id}`）" in reply["content"]


async def test_pure_question_skips_architecture_and_code_stages(world: World) -> None:
    """純問答後不再跑 Metadata、發布、架構設計（A03）與程式碼階段：全部 skipped、沒有執行紀錄，
    不停在確認文件閘門，任務直接成功。"""
    tag = _tag()
    # 腳本只有 A02 的一步：只要 A03 被執行就會因沒有需求文件失敗（或要求下一個腳本步驟）
    fake = FakeProvider([answer_step(answer="出差住宿每晚上限 2500 元 [K1]。", cited=["K1"])])
    with world.worker(fake):
        await world.upload(f"差旅規定 {tag}", _travel_text(tag))
        data = await world.generate(
            world.user_a, world.project_a, f"{_loud(tag)} 公司差旅規定住宿上限是多少"
        )

    task = data["task"]
    assert task["status"] == "succeeded" and task["error"] is None
    later = {s.key for s in STAGES} - {"requirement"}
    assert "architecture" in later
    statuses = {c["stage"]: c["status"] for c in task["children"]}
    assert statuses == {"requirement": "succeeded", **dict.fromkeys(later, "skipped")}
    assert task["result"]["stages"]["architecture"] == "skipped"
    executions = await world.rows(
        select(AgentExecution.agent_code)
        .join(AgentTask, AgentTask.id == AgentExecution.task_id)
        .where(AgentTask.parent_task_id == uuid.UUID(str(task["id"])))
    )
    assert [row.agent_code for row in executions] == ["A02"]  # 沒有 A03 的執行紀錄
    assert len(fake.requests) == 1


async def test_pure_question_without_knowledge_replies_fixed_message(world: World) -> None:
    # 模型想回答但沒有任何檢索結果：不用模型的內容，固定回「知識庫沒有相關文件」
    fake = FakeProvider([answer_step(answer="我猜是 3000 元。", cited=["K1"])])
    with world.worker(fake):
        data = await world.generate(
            world.user_a, world.project_a, f"what is the annual trip allowance {_tag()}"
        )
    assert data["task"]["status"] == "succeeded"
    assert data["task"]["result"]["answered"] is False
    reply = (await world.messages(world.user_a, data["conversation_id"]))[-1]
    assert NOT_FOUND in reply["content"] and "3000" not in reply["content"]
    assert SECTION not in reply["content"]


async def test_pure_question_not_answerable_replies_fixed_message(world: World) -> None:
    tag = _tag()
    fake = FakeProvider([answer_step(answerable=False)])
    with world.worker(fake):
        await world.upload(f"差旅規定 {tag}", _travel_text(tag))
        data = await world.generate(
            world.user_a, world.project_a, f"{_loud(tag)} 公司差旅規定是什麼"
        )
    reply = (await world.messages(world.user_a, data["conversation_id"]))[-1]
    assert NOT_FOUND in reply["content"] and SECTION not in reply["content"]


async def test_answer_without_valid_sources_is_sent_back_to_the_model(world: World) -> None:
    tag = _tag()
    fake = FakeProvider(
        [
            answer_step(answer="上限 2500 元。", cited=[]),
            answer_step(answer="上限 2500 元 [K1]。", cited=["K1"]),
        ]
    )
    with world.worker(fake):
        await world.upload(f"差旅規定 {tag}", _travel_text(tag))
        data = await world.generate(
            world.user_a, world.project_a, f"{_loud(tag)} 公司差旅規定住宿上限"
        )
    assert data["task"]["status"] == "succeeded" and len(fake.requests) == 2
    feedback = fake.requests[1].messages[-1].content
    assert "cited_sources" in str(feedback)
    reply = (await world.messages(world.user_a, data["conversation_id"]))[-1]
    assert SECTION in reply["content"]


# ---- (d) 檢索失敗 ----


async def test_embedding_not_configured_only_warns_and_task_succeeds(world: World) -> None:
    fake = FakeProvider(
        [submit_step(cited_sources=["K1"]), summary_step(), *generation_steps(), contract_step()]
    )
    with world.worker(fake, embedding=False):
        data = await world.generate(world.user_a, world.project_a, "幫我建一個設備借用系統")
        task = await world.continue_generation(world.user_a, data)
    assert task["status"] == "succeeded"
    [execution] = [
        e for e in await world.logs(world.user_a, data["task_id"]) if e["stage"] == "requirement"
    ]
    warnings = [
        e for e in execution["log"] if e.get("type") == "warning" and e.get("step") == "retrieve"
    ]
    assert [w["reason"] for w in warnings] == ["knowledge_search_failed"]
    assert _knowledge_entries(execution) == []
    docs = await world.documents_of(data["conversation_id"])
    assert SECTION not in (docs["prd"].content or "")


async def test_embedding_provider_unavailable_only_warns(world: World) -> None:
    world.embedding.script.extend([FakeStep.error(503)] * 5)
    fake = FakeProvider([submit_step(), summary_step(), *generation_steps(), contract_step()])
    with world.worker(fake):
        data = await world.generate(world.user_a, world.project_a, "幫我建一個設備借用系統")
        task = await world.continue_generation(world.user_a, data)
    assert task["status"] == "succeeded"
    [execution] = [
        e for e in await world.logs(world.user_a, data["task_id"]) if e["stage"] == "requirement"
    ]
    assert any(e.get("reason") == "knowledge_search_failed" for e in execution["log"])


# ---- (e) 權限 ----


async def test_documents_the_initiator_cannot_see_never_appear(world: World) -> None:
    tag = _tag()
    secret_title = f"B 部門薪資辦法 {tag}"
    public_title = f"差旅規定 {tag}"
    secret_text = f"{_loud(tag)} 薪資辦法：每年 7 月依績效調薪，調幅上限 5%，差旅規定另計。"
    fake_a = FakeProvider(
        [submit_step(cited_sources=["K1", "K2"]), summary_step(), contract_step()]
    )
    fake_b = FakeProvider(
        [submit_step(cited_sources=["K1", "K2"]), summary_step(), contract_step()]
    )
    with world.worker(fake_a):
        secret_id = await world.upload(secret_title, secret_text, world.dept_b)
        public_id = await world.upload(public_title, _travel_text(tag))
        data_a = await world.generate(
            world.user_a, world.project_a, f"{_loud(tag)} 薪資辦法 調薪 差旅規定 建一個申請系統"
        )
    with world.worker(fake_b):
        data_b = await world.generate(
            world.user_b, world.project_b, f"{_loud(tag)} 薪資辦法 調薪 差旅規定 建一個申請系統"
        )

    # 部門 A 的使用者：只看得到全公司的差旅規定，看不到 B 部門的文件
    prompt_a = _user_prompt(fake_a)
    assert (
        public_title in prompt_a
        and secret_title not in prompt_a
        and "調薪" not in prompt_a.split("## 使用者在這段對話")[0]
    )
    [execution_a] = [
        e for e in await world.logs(world.user_a, data_a["task_id"]) if e["stage"] == "requirement"
    ]
    ids_a = {h["document_id"] for h in _knowledge_entries(execution_a)[0]["hits"]}
    assert public_id in ids_a and secret_id not in ids_a
    docs_a = await world.documents_of(data_a["conversation_id"])
    assert secret_id not in (docs_a["prd"].content or "")
    assert secret_id not in str(docs_a["structured"].structured)

    # 對照：B 部門的使用者看得到
    [execution_b] = [
        e for e in await world.logs(world.user_b, data_b["task_id"]) if e["stage"] == "requirement"
    ]
    ids_b = {h["document_id"] for h in _knowledge_entries(execution_b)[0]["hits"]}
    assert {public_id, secret_id} <= ids_b
    assert secret_title in _user_prompt(fake_b)


# ---- (f) 命中統計 ----


async def test_each_retrieval_adds_one_hit_per_document(world: World) -> None:
    tag = _tag()
    fake = FakeProvider(
        [
            submit_step(),
            summary_step(),
            contract_step(),
            submit_step(),
            summary_step(),
            contract_step(),
        ]
    )
    with world.worker(fake):
        document_id = await world.upload(f"差旅規定 {tag}", _travel_text(tag))
        assert await world.hit_count(document_id) == 0
        await world.generate(world.user_a, world.project_a, f"{_loud(tag)} 出差住宿上限 建申請系統")
        assert await world.hit_count(document_id) == 1
        await world.generate(
            world.user_a, world.project_a, f"{_loud(tag)} 出差住宿上限 再建一個系統"
        )
        assert await world.hit_count(document_id) == 2
