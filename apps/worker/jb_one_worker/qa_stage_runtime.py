"""`testing` 階段（A09，P5-b1 #75）的 `QaStageRuntime` 資料庫實作。

在 `DbAgentRuntime` 之上加：

- `run_qa`：對應用目前的測試版本（`test_version_id`）建立 `qa_runs`（`triggered_by=agent`、
  `task_id`＝這個子任務、`requested_by`＝發起任務的人），**在同一個 worker 程序內直接執行**
  （不排 Celery 再輪詢：一般 worker 只有一個並行名額時會自己等自己，同 `app_release` 的部署）。
  任務被取消時 QA 在下一個案例之前停下（之後不再呼叫 runtime），再丟 `TaskCancelledError`。
- `save_stage_result`：失敗前把 QA 摘要寫進子任務的 `result`（畫面的測試階段卡要顯示）。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from app.core.errors import AppError
from app.models import AgentTask
from app.schemas.common import ErrorCode
from app.services.qa_runs import start_run
from jb_one_agents.agents import AgentError
from jb_one_agents.agents.qa import QaRunOutcome
from jb_one_worker.agent_runtime import DbAgentRuntime, TaskCancelledError
from jb_one_worker.qa_runs import run_qa_run


class DbQaStageRuntime(DbAgentRuntime):
    async def _task_cancelled(self) -> bool:
        try:
            await self._check_cancelled()
        except TaskCancelledError:
            return True
        return False

    async def run_qa(self) -> QaRunOutcome:
        await self._check_cancelled()
        async with self._res.session_factory() as session:
            application = await self._application(session)
            parent = await session.get(AgentTask, self._task.parent_task_id)
            assert parent is not None  # noqa: S101 - 子任務一定有父任務
            try:
                run = await start_run(
                    session,
                    application,
                    None,
                    triggered_by="agent",
                    requested_by=parent.created_by,
                    task_id=self._task.id,
                )
            except AppError as exc:
                if exc.code == ErrorCode.QA_RUN_IN_PROGRESS:
                    raise AgentError(
                        "QA_ENVIRONMENT_UNAVAILABLE",
                        "這個應用已有 QA 正在執行，請等它完成後在應用的「測試」分頁重新執行",
                    ) from None
                raise AgentError("QA_ENVIRONMENT_UNAVAILABLE", exc.message) from None
            run_id = run.id
        await self.log("tool", tool="qa_run", qa_run_id=str(run_id))
        result = await run_qa_run(run_id, cancel_check=self._task_cancelled)
        if await self._task_cancelled():
            raise TaskCancelledError(str(self._task.id))
        if isinstance(result, str):
            raise AgentError(
                "QA_ENVIRONMENT_UNAVAILABLE", f"QA 執行沒有開始（狀態 {result}），請重新執行"
            )
        return QaRunOutcome(
            qa_run_id=result.qa_run_id,
            application_id=result.application_id,
            app_version_id=result.app_version_id,
            version=result.version,
            status=result.status,
            summary=result.summary,
            error_code=result.error_code,
            error_message=result.error_message,
        )

    async def save_stage_result(self, data: dict[str, Any]) -> None:
        async with self._res.session_factory() as session:
            child = await session.scalar(
                select(AgentTask).where(AgentTask.id == self._task.id).with_for_update()
            )
            if child is not None:
                child.result = {**(child.result or {}), **data}
                await session.commit()


__all__ = ["DbQaStageRuntime"]
