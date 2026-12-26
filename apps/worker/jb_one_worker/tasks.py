"""Celery 任務入口。api 建完任務樹後呼叫 `enqueue_agent_task(task_id)`（內部是 `delay()`）。"""

from __future__ import annotations

import uuid

import structlog

from jb_one_worker._async import run_sync
from jb_one_worker.celery_app import celery_app
from jb_one_worker.runner import run_task

RUN_AGENT_TASK = "jb_one.run_agent_task"


@celery_app.task(name=RUN_AGENT_TASK)
def run_agent_task(task_id: str) -> str:
    """執行父任務；回傳最終狀態（succeeded／failed…，或 skipped：任務不是 queued）。"""
    # 這個任務期間的每行日誌都帶 task_id（Agent 任務），見 observability
    with structlog.contextvars.bound_contextvars(task_id=task_id):
        return run_sync(run_task(uuid.UUID(task_id)))


def enqueue_agent_task(task_id: uuid.UUID) -> None:
    run_agent_task.delay(str(task_id))


# ---- 知識庫（P6-f，#70）----

PROCESS_KNOWLEDGE_DOCUMENT = "jb_one.process_knowledge_document"


async def _process_knowledge_document(document_id: uuid.UUID, version: int) -> str:
    from app.services.knowledge_processing import process_document
    from jb_one_worker.runtime import open_resources

    async with open_resources() as resources:
        return await process_document(
            resources.session_factory, resources.gateway, resources.settings, document_id, version
        )


@celery_app.task(name=PROCESS_KNOWLEDGE_DOCUMENT)
def process_knowledge_document(document_id: str, version: int) -> str:
    """抽文字 → 切段 → embedding → 寫入段落；回傳 ready／failed／skipped（版本已過期或已刪除）。"""
    return run_sync(_process_knowledge_document(uuid.UUID(document_id), int(version)))


def enqueue_knowledge_document(document_id: uuid.UUID, version: int) -> None:
    process_knowledge_document.delay(str(document_id), version)
