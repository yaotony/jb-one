"""QA 執行任務（P5-b1 #75）：走預設的 `agents` 佇列（一般 worker；只用 HTTP 呼叫 runtime，
不需要 Docker）。

api 建好 `queued` 的 QA 執行後呼叫 `enqueue_qa_run(qa_run_id)`。任務樹的 `testing` 階段不經這裡，
在同一個 worker 程序內直接執行（見 `qa_stage_runtime`）。
"""

from __future__ import annotations

import uuid

import structlog

from jb_one_worker._async import run_sync
from jb_one_worker.celery_app import celery_app
from jb_one_worker.qa_runs import run_qa_run

RUN_QA = "jb_one.run_qa"


async def _run(qa_run_id: uuid.UUID) -> str:
    result = await run_qa_run(qa_run_id)
    return result if isinstance(result, str) else result.status


@celery_app.task(name=RUN_QA)
def run_qa(qa_run_id: str) -> str:
    """執行一次 QA；回傳最終狀態（passed／failed／error／cancelled，或略過時的目前狀態）。"""
    with structlog.contextvars.bound_contextvars(qa_run_id=qa_run_id):
        return run_sync(_run(uuid.UUID(qa_run_id)))


def enqueue_qa_run(qa_run_id: uuid.UUID) -> None:
    run_qa.apply_async(args=(str(qa_run_id),))
