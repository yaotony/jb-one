"""部署任務「派工＋輪詢」步驟範本（給 #54）的單元測試：不需要資料庫或 Redis。"""

from __future__ import annotations

import uuid

import pytest

from jb_one_runtime.contracts import DeployResult
from jb_one_worker.deploys import DeployContext, DeployStepError, DispatchAndPollStep, StepPoll


def _ctx() -> DeployContext:
    result = DeployResult(
        status="applied",
        app_version_id=uuid.uuid4(),
        from_app_version_id=None,
        is_rollback=False,
        operations=[],
        destructive=[],
        retained=[],
        applied_at=None,
    )
    return DeployContext(uuid.uuid4(), uuid.uuid4(), result.app_version_id, result, {})


class _FakeServices(DispatchAndPollStep):
    name = "services"
    plan_key = "services"
    poll_interval_seconds = 0.0

    def __init__(self, polls: list[StepPoll], timeout: float = 5.0) -> None:
        self.polls = polls
        self.timeout_seconds = timeout
        self.dispatched = 0

    async def dispatch(self, ctx: DeployContext) -> str:
        self.dispatched += 1
        return "job-1"

    async def poll(self, ctx: DeployContext, job_id: str) -> StepPoll:
        assert job_id == "job-1"
        return self.polls.pop(0) if len(self.polls) > 1 else self.polls[0]


async def test_dispatch_and_poll_writes_plan_section_on_success() -> None:
    step = _FakeServices(
        [StepPoll("running"), StepPoll("running"), StepPoll("succeeded", detail=[{"code": "q"}])]
    )
    ctx = _ctx()

    await step(ctx)

    assert step.dispatched == 1
    assert ctx.plan["services"] == [{"code": "q"}]
    assert [entry["event"] for entry in ctx.log] == ["services_dispatched", "services_succeeded"]


async def test_dispatch_and_poll_failure_raises_step_error() -> None:
    step = _FakeServices(
        [
            StepPoll(
                "failed", detail={"code": "q"}, error_code="SERVICE_START_FAILED", message="壞了"
            )
        ]
    )
    ctx = _ctx()

    with pytest.raises(DeployStepError) as exc:
        await step(ctx)

    assert exc.value.error_code == "SERVICE_START_FAILED" and exc.value.message == "壞了"
    assert ctx.plan["services"] == {"code": "q"}


async def test_dispatch_and_poll_times_out() -> None:
    step = _FakeServices([StepPoll("running")], timeout=0.0)

    with pytest.raises(DeployStepError) as exc:
        await step(_ctx())

    assert exc.value.error_code == "STEP_TIMEOUT"
