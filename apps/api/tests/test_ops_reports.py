"""維運報告（#59）：metrics 數字（固定假資料逐項核對）、Markdown 模板、AI 摘要與關閉、PDF、
排程產生（週／月、不重複）、手動產生 API、權限矩陣、migration。

固定假資料放在 2026-11-02（週一）～2026-11-09 的 Asia/Taipei 一週，與其他測試的資料
（都在「現在」）不重疊；每個測試前後清掉相關資料表。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import create_engine, create_session_factory
from app.core.ops_config import OpsConfig
from app.core.permissions import AUDITOR, DEPARTMENT_ADMIN, GENERAL_USER, IT_ADMIN, SYSTEM_ADMIN
from app.models import (
    AgentTask,
    Attachment,
    AuditLog,
    BackupRun,
    Incident,
    LlmCall,
    OpsReport,
    OpsSetting,
    RemediationAction,
)
from app.services.llm_calls import SqlCallLogStore
from app.services.ops_clients import MetricSample, MonitoringUnavailableError
from app.services.ops_reports.metrics import DISK_QUERY, ReportSources, collect_metrics
from app.services.ops_reports.pdf import markdown_to_pdf
from app.services.ops_reports.periods import (
    Period,
    PeriodError,
    custom_period,
    previous_month,
    previous_week,
)
from app.services.ops_reports.service import generate_report
from app.services.ops_testing import FakePrometheus, fake_ops_clients
from jb_one_llm import AIGateway, MonthlyUsage, RedisStateStore
from jb_one_llm.testing import (
    FakeProvider,
    FakeStep,
    InMemoryCallLogStore,
    gateway_test_settings,
    make_test_gateway,
)
from jb_one_worker.celery_app import celery_app
from jb_one_worker.ops_reports.schedule import (
    MONTHLY_ENTRY,
    MONTHLY_REPORT,
    WEEKLY_ENTRY,
    WEEKLY_REPORT,
    ops_reports_celery_settings,
)
from jb_one_worker.ops_reports.tasks import (
    generate_monthly_report,
    generate_weekly_report,
    override_ops_reports,
)
from jb_one_worker.runtime import override_runtime
from jb_one_worker.settings import WorkerSettings
from tests.conftest import ClientFactory, create_user
from tests.project_helpers import sign_in

pytestmark = pytest.mark.integration

REPORTS = "/api/v1/ops/reports"
TZ = ZoneInfo("Asia/Taipei")
DB_SIZE = 5_000_000
PREVIOUS_DB_SIZE = 4_000_000
WEEK = Period(
    "weekly",
    datetime(2026, 11, 2, tzinfo=TZ).astimezone(UTC),
    datetime(2026, 11, 9, tzinfo=TZ).astimezone(UTC),
)


def local(day: int, hour: int = 0, minute: int = 0, month: int = 11) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=TZ).astimezone(UTC)


async def _run(database_url: str, work: Callable[[AsyncSession], Any]) -> Any:
    engine = create_async_engine(database_url)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            result = await work(session)
            await session.commit()
            return result
    finally:
        await engine.dispose()


async def clean(database_url: str) -> None:
    async def work(session: AsyncSession) -> None:
        for model in (
            RemediationAction,
            Incident,
            BackupRun,
            Attachment,
            OpsReport,
            OpsSetting,
        ):
            await session.execute(delete(model))
        await session.execute(delete(AgentTask).where(AgentTask.task_type == "diagnose"))
        await session.execute(delete(LlmCall).where(LlmCall.masked_prompt_hash.like("fixture-%")))
        await session.execute(delete(LlmCall).where(LlmCall.agent_code == "ops_report"))

    await _run(database_url, work)


@pytest.fixture
async def db(migrated_database: str) -> AsyncIterator[str]:
    await clean(migrated_database)
    yield migrated_database
    await clean(migrated_database)


def _incident(
    rule: str,
    target: str,
    severity: str,
    status: str,
    first_seen: datetime,
    *,
    resolved_at: datetime | None = None,
    recovered: datetime | None = None,
) -> Incident:
    return Incident(
        rule_code=rule,
        target=target,
        fingerprint=f"{rule}:{target}:{uuid.uuid4().hex[:8]}",
        severity=severity,
        status=status,
        source="alertmanager",
        service=target,
        title=f"{rule} {target}",
        first_seen=first_seen,
        last_seen=resolved_at or recovered or first_seen,
        resolved_at=resolved_at,
        source_recovered_at=recovered,
    )


def _action(incident: Incident, status: str, by: str = "agent") -> RemediationAction:
    return RemediationAction(
        incident_id=incident.id,
        action_code="restart_service",
        target=incident.target,
        status=status,
        triggered_by=by,
        started_at=local(3, 12),
    )


def _call(agent: str, status: str, at: datetime, tin: int, tout: int, cost: str | None) -> LlmCall:
    return LlmCall(
        created_at=at,
        provider="anthropic",
        model="claude-test",
        status=status,
        input_tokens=tin,
        output_tokens=tout,
        cost_twd=None if cost is None else Decimal(cost),
        masked_prompt_hash=f"fixture-{uuid.uuid4().hex}",
        agent_code=agent,
    )


async def seed_fixture(database_url: str, admin_id: uuid.UUID, project_id: uuid.UUID) -> None:
    """固定假資料；各項預期值見 `test_metrics_numbers`。"""

    async def work(session: AsyncSession) -> None:
        i1 = _incident(
            "service_unhealthy",
            "api",
            "critical",
            "resolved",
            local(3, 10),
            resolved_at=local(3, 11),
            recovered=local(3, 10, 30),
        )
        i2 = _incident(
            "service_unhealthy",
            "worker",
            "high",
            "resolved",
            local(3, 10, 15),
            resolved_at=local(3, 10, 45),
        )
        i3 = _incident(
            "service_unhealthy",
            "api",
            "high",
            "false_positive",
            local(4, 9),
            resolved_at=local(4, 9, 5),
        )
        i4 = _incident(
            "api_5xx_ratio", "api", "medium", "resolved", local(5, 9), resolved_at=local(5, 10)
        )
        i5 = _incident("disk_usage", "node", "low", "open", local(6, 9))
        i6 = _incident(
            "service_unhealthy",
            "redis",
            "high",
            "resolved",
            local(1, 23),
            resolved_at=local(2, 2),
            recovered=local(2, 1),
        )
        session.add_all([i1, i2, i3, i4, i5, i6])
        await session.flush()
        session.add_all(
            [
                _action(i1, "succeeded"),
                _action(i2, "failed"),
                _action(i2, "succeeded"),
                _action(i4, "verification_failed"),
                _action(i4, "succeeded"),
                _action(i5, "refused"),
                _action(i5, "succeeded", by="user"),
                _action(i3, "succeeded"),  # 誤報的異常不在統計對象裡
            ]
        )
        session.add_all(
            [
                _call("A02", "succeeded", local(3, 9), 1000, 500, "1.5"),
                _call("A02", "succeeded", local(4, 9), 2000, 800, "2.25"),
                _call("A04", "failed", local(4, 10), 0, 0, "0"),
                _call("A04", "succeeded", local(5, 10), 100, 50, None),
                _call("A02", "succeeded", local(9, 1), 100, 100, "100"),  # 期間之後
                _call("A02", "succeeded", local(15, 9, month=10), 10, 10, "10"),  # 上個月
            ]
        )
        for status, finished, size in (
            ("succeeded", local(3, 2, 30), 1000),
            ("failed", local(4, 2, 30), None),
            ("succeeded", local(5, 2, 30), 2048),
            ("succeeded", local(9, 2, 30), 9999),  # 期間之後
        ):
            session.add(
                BackupRun(
                    kind="postgres",
                    status=status,
                    trigger="scheduled",
                    started_at=finished,
                    finished_at=finished,
                    size_bytes=size,
                )
            )
        for at in (
            local(3, 0, 30),
            local(3, 12),
            local(3, 23, 30),
            local(5, 9),
            local(8, 23, 59),
            local(8, 23, 59),
            local(9, 0, 0),
        ):
            session.add(
                AgentTask(
                    agent_code="A12",
                    created_by=admin_id,
                    task_type="diagnose",
                    name="診斷",
                    status="succeeded",
                    input={},
                    budget_tokens=1000,
                    timeout_seconds=60,
                    max_retries=0,
                    created_at=at,
                )
            )
        for size, at in ((1000, local(20, month=10)), (500, local(4, 9)), (300, local(10, 9))):
            session.add(
                Attachment(
                    project_id=project_id,
                    filename="a.txt",
                    mime="text/plain",
                    size_bytes=size,
                    storage_path=f"x/{uuid.uuid4().hex}",
                    created_by=admin_id,
                    created_at=at,
                )
            )
        session.add(
            OpsReport(  # 上一期報告：資料庫大小用來算變化
                period_type="weekly",
                period_start=local(26, month=10),
                period_end=local(2),
                title="上週",
                content="x",
                metrics={"capacity": {"database_size_bytes": PREVIOUS_DB_SIZE}},
                generated_by="schedule",
            )
        )

    await _run(database_url, work)


async def _fixture(database_url: str) -> uuid.UUID:
    admin = await create_user(database_url, roles=(IT_ADMIN,))
    engine = create_async_engine(database_url)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            from app.models import Project, User

            department_id = await session.scalar(
                select(User.department_id).where(User.id == admin.id)
            )
            assert department_id is not None
            project = Project(name="報告測試", owner_id=admin.id, department_id=department_id)
            session.add(project)
            await session.commit()
            project_id = project.id
    finally:
        await engine.dispose()
    await seed_fixture(database_url, admin.id, project_id)
    return admin.id


def _sources() -> ReportSources:
    async def size(_: AsyncSession) -> int:
        return DB_SIZE

    return ReportSources(db_size=size)


def _prometheus() -> FakePrometheus:
    return FakePrometheus(
        {
            DISK_QUERY: [
                MetricSample({"instance": "n1", "mountpoint": "/"}, 71.26),
                MetricSample({"instance": "n1", "mountpoint": "/data"}, 55.0),
            ]
        }
    )


@pytest.fixture
def factory_for() -> Callable[[str], Any]:
    engines: list[Any] = []

    def make(database_url: str) -> async_sessionmaker[AsyncSession]:
        engine = create_engine(database_url)
        engines.append(engine)
        return create_session_factory(engine)

    return make


# ---- 期間 ----


def test_periods() -> None:
    now = datetime(2026, 11, 9, 8, 0, tzinfo=TZ)  # 週一
    assert previous_week(now, TZ) == WEEK
    month = previous_month(datetime(2026, 12, 1, 8, 0, tzinfo=TZ), TZ)
    assert (month.start, month.end) == (local(1), datetime(2026, 12, 1, tzinfo=TZ).astimezone(UTC))
    # 跨年
    jan = previous_month(datetime(2027, 1, 1, 8, 0, tzinfo=TZ), TZ)
    assert jan.start == datetime(2026, 12, 1, tzinfo=TZ).astimezone(UTC)
    from datetime import date

    now_ = datetime(2026, 12, 25, tzinfo=TZ)
    weekly = custom_period("weekly", date(2026, 11, 2), None, now=now_, tz=TZ)
    assert (weekly.start, weekly.end) == (WEEK.start, WEEK.end)
    monthly = custom_period("monthly", date(2026, 2, 10), None, now=now_, tz=TZ)
    assert monthly.end == datetime(2026, 3, 1, tzinfo=TZ).astimezone(UTC)
    for args in (
        (date(2026, 11, 5), date(2026, 11, 4)),
        (date(2026, 12, 30), None),
        (date(2024, 1, 1), date(2026, 1, 1)),
    ):
        with pytest.raises(PeriodError):
            custom_period("weekly", args[0], args[1], now=now_, tz=TZ)


def test_beat_schedule() -> None:
    settings = ops_reports_celery_settings(OpsConfig(ops_report_schedule="09:15"))
    weekly = settings["beat_schedule"][WEEKLY_ENTRY]
    monthly = settings["beat_schedule"][MONTHLY_ENTRY]
    assert weekly["task"] == WEEKLY_REPORT and monthly["task"] == MONTHLY_REPORT
    assert weekly["schedule"].day_of_week == {1} and weekly["schedule"].hour == {9}
    assert weekly["schedule"].minute == {15}
    assert monthly["schedule"].day_of_month == {1}
    assert weekly["options"]["queue"] == "ops"
    assert ops_reports_celery_settings(OpsConfig(ops_report_enabled=False))["beat_schedule"] == {}
    assert WEEKLY_ENTRY in celery_app.conf.beat_schedule
    assert MONTHLY_ENTRY in celery_app.conf.beat_schedule
    assert "jb_one_worker.ops_reports.tasks" in celery_app.conf.include


def test_config_schedule_validation() -> None:
    with pytest.raises(ValueError, match="HH:MM"):
        OpsConfig(ops_report_schedule="25:00")


# ---- metrics ----


async def test_metrics_numbers(db: str, factory_for: Callable[[str], Any]) -> None:
    await _fixture(db)
    factory = factory_for(db)
    async with factory() as session:
        m = await collect_metrics(
            session,
            WEEK,
            TZ,
            clients=fake_ops_clients(prometheus=_prometheus()),
            sources=_sources(),
        )
    assert m["period"]["seconds"] == 7 * 86400 and m["period"]["timezone"] == "Asia/Taipei"
    # 可用性：api 10:00-10:30、worker 10:15-10:45 聯集 45 分；redis 11/2 00:00-01:00 共 60 分；
    # 誤報不計
    av = m["availability"]
    assert av["downtime_seconds"] == 6300 and av["outage_count"] == 3
    assert av["percent"] == 98.958
    assert av["source"] == "incidents:service_unhealthy"
    assert {s["service"]: (s["downtime_seconds"], s["outages"]) for s in av["services"]} == {
        "api": (1800, 1),
        "redis": (3600, 1),
        "worker": (1800, 1),
    }
    # 異常數（期間內建立，不含 11/1 的 redis）
    assert m["incidents"]["total"] == 5
    assert m["incidents"]["by_severity"] == {"critical": 1, "high": 2, "medium": 1, "low": 1}
    assert m["incidents"]["by_status"] == {"false_positive": 1, "open": 1, "resolved": 3}
    assert m["mttr"] == {"resolved_count": 3, "mean_seconds": 3000, "max_seconds": 3600}
    rem = m["remediation"]
    assert rem["incident_count"] == 4 and rem["auto_fixed_incidents"] == 3
    assert rem["auto_fix_percent"] == 75.0
    assert rem["agent_actions"] == {
        "executed": 5,
        "succeeded": 3,
        "verification_failed": 1,
        "failed": 1,
        "refused": 1,
        "precheck_failed": 0,
    }
    assert rem["success_percent"] == 60.0
    assert m["false_positive"] == {"count": 1, "percent": 20.0}
    # Token 與成本
    llm = m["llm"]
    assert (llm["calls"], llm["failed_calls"], llm["unpriced_calls"]) == (4, 1, 1)
    assert (llm["input_tokens"], llm["output_tokens"], llm["cost_twd"]) == (3100, 1350, 3.75)
    assert llm["by_agent"] == [
        {"agent_code": "A02", "calls": 2, "tokens": 4300, "cost_twd": 3.75},
        {"agent_code": "A04", "calls": 2, "tokens": 150, "cost_twd": 0.0},
    ]
    # 容量
    cap = m["capacity"]
    assert cap["database_size_bytes"] == DB_SIZE
    assert cap["database_size_change_bytes"] == DB_SIZE - PREVIOUS_DB_SIZE
    assert cap["attachments"] == {"files": 2, "total_bytes": 1500, "added_bytes": 500}
    assert cap["disk"]["available"] is True and cap["disk"]["max_used_percent"] == 71.3
    assert [v["used_percent"] for v in cap["disk"]["volumes"]] == [71.3, 55.0]
    tasks = cap["daily_tasks"]
    assert tasks["total"] == 6 and tasks["average_per_day"] == 0.9
    assert (tasks["peak_date"], tasks["peak_count"]) == ("2026-11-03", 3)
    assert {d["date"]: d["count"] for d in tasks["by_day"] if d["count"]} == {
        "2026-11-03": 3,
        "2026-11-05": 1,
        "2026-11-08": 2,
    }
    assert len(tasks["by_day"]) == 7
    assert [c["month"] for c in cap["monthly_cost"]] == [
        "2026-06",
        "2026-07",
        "2026-08",
        "2026-09",
        "2026-10",
        "2026-11",
    ]
    assert cap["monthly_cost"][4] == {"month": "2026-10", "calls": 1, "cost_twd": 10.0}
    assert cap["monthly_cost"][5] == {"month": "2026-11", "calls": 4, "cost_twd": 3.75}
    # 備份
    assert m["backups"] == {
        "total": 3,
        "succeeded": 2,
        "failed": 1,
        "success_percent": 66.7,
        "last_status": "succeeded",
        "last_finished_at": local(5, 2, 30).isoformat(),
        "last_success_at": local(5, 2, 30).isoformat(),
        "last_success_size_bytes": 2048,
    }


async def test_metrics_empty_and_prometheus_down(
    db: str, factory_for: Callable[[str], Any]
) -> None:
    prom = FakePrometheus()
    prom.fail = True
    async with factory_for(db)() as session:
        m = await collect_metrics(
            session, WEEK, TZ, clients=fake_ops_clients(prometheus=prom), sources=_sources()
        )
    assert m["availability"]["percent"] == 100.0 and m["availability"]["outage_count"] == 0
    assert m["incidents"]["total"] == 0 and m["mttr"]["mean_seconds"] is None
    assert m["remediation"]["auto_fix_percent"] is None
    assert m["false_positive"]["percent"] is None
    assert m["llm"]["calls"] == 0 and m["llm"]["by_agent"] == []
    assert m["capacity"]["database_size_change_bytes"] is None
    assert m["capacity"]["disk"] == {
        "source": "prometheus",
        "available": False,
        "volumes": [],
        "max_used_percent": None,
    }
    assert m["backups"]["total"] == 0 and m["backups"]["success_percent"] is None
    assert isinstance(MonitoringUnavailableError("x"), Exception)


# ---- 產生報告：模板、AI ----

SECTIONS = [
    "## 關鍵指標",
    "## 可用性",
    "## 異常紀錄",
    "## 自動修復與誤報",
    "## Token 與成本",
    "## 容量趨勢",
    "## 備份狀態",
    "## 資料來源與說明",
]


async def _generate(
    db: str,
    factory_for: Callable[[str], Any],
    gateway: AIGateway,
    *,
    config: OpsConfig | None = None,
    ai_summary: bool = True,
    generated_by: str = "user",
) -> OpsReport:
    report = await generate_report(
        factory_for(db),
        period=WEEK,
        tz=TZ,
        generated_by=generated_by,
        user_id=None,
        clients=fake_ops_clients(prometheus=_prometheus()),
        gateway=gateway,
        config=config or OpsConfig(),
        sources=_sources(),
        ai_summary=ai_summary,
        now=datetime(2026, 11, 9, 8, 0, tzinfo=TZ),
    )
    assert report is not None
    return report


def _positions(content: str, headings: list[str]) -> list[int]:
    return [content.index(h) for h in headings]


async def test_report_markdown_and_ai_summary(db: str, factory_for: Callable[[str], Any]) -> None:
    await _fixture(db)
    fake = FakeProvider(
        [FakeStep.reply("### 摘要\n本週穩定。\n# 不該是一級標題\n### 建議\n- 檢查磁碟")]
    )
    report = await _generate(db, factory_for, make_test_gateway(providers=[fake]))
    content = report.content
    assert content.startswith("# 維運週報 2026-11-02 ～ 2026-11-08\n")
    assert "統計期間：2026-11-02 00:00 ～ 2026-11-08 23:59（Asia/Taipei）" in content
    assert "手動產生" in content
    positions = _positions(content, ["## 摘要與建議", *SECTIONS])
    assert positions == sorted(positions)  # 段落順序固定
    assert content.count("\n# ") == 0 and "### 不該是一級標題" in content  # AI 標題被降級
    # 數字來自 metrics
    assert "| 可用性（估算） | 98.958% |" in content
    assert "| 異常數 | 5 |" in content
    assert "| MTTR（平均修復時間） | 50 分 |" in content
    assert "| 自動修復比例 | 75% |" in content
    assert "| 誤報率 | 20% |" in content
    assert "| AI 成本 | NT$3.75 |" in content
    assert "| 備份成功率 | 66.7% |" in content
    assert "資料庫大小：4.8 MB（較上一期 +976.6 KB）" in content
    assert report.metrics["ai_summary"]["status"] == "generated"
    # 只送統計數字給模型；呼叫記錄在 llm_calls
    sent = fake.requests[0]
    assert "api" in str(sent) and "daily_tasks" in str(sent) and "by_day" not in str(sent)
    # 存進資料庫
    async with factory_for(db)() as session:
        stored = await session.get(OpsReport, report.id)
        assert stored is not None and stored.metrics["incidents"]["total"] == 5


@pytest.mark.parametrize("how", ["setting", "env", "request"])
async def test_ai_disabled_still_generates_full_report(
    db: str, factory_for: Callable[[str], Any], how: str
) -> None:
    await _fixture(db)
    fake = FakeProvider([FakeStep.reply("不應被呼叫")])
    config = OpsConfig(ops_report_ai_summary_enabled=how != "env")
    if how == "setting":
        await _run(db, lambda s: _add(s, OpsSetting(key="report_ai_summary_enabled", value=False)))
    report = await _generate(
        db,
        factory_for,
        make_test_gateway(providers=[fake]),
        config=config,
        ai_summary=how != "request",
    )
    assert fake.requests == []
    assert "## 摘要與建議" not in report.content
    assert all(h in report.content for h in SECTIONS)
    assert report.metrics["ai_summary"]["status"] == "disabled"
    assert report.metrics["incidents"]["total"] == 5


async def _add(session: AsyncSession, row: object) -> None:
    session.add(row)


async def test_setting_enabled_overrides_env_disabled(
    db: str, factory_for: Callable[[str], Any]
) -> None:
    fake = FakeProvider([FakeStep.reply("### 摘要\nOK")])
    await _run(db, lambda s: _add(s, OpsSetting(key="report_ai_summary_enabled", value=True)))
    report = await _generate(
        db,
        factory_for,
        make_test_gateway(providers=[fake]),
        config=OpsConfig(ops_report_ai_summary_enabled=False),
    )
    assert "## 摘要與建議" in report.content


async def test_ai_failure_skips_section_only(db: str, factory_for: Callable[[str], Any]) -> None:
    # Gateway 錯誤（供應商一直 500）→ 略過；一般例外 → failed；都不影響報告
    broken = FakeProvider(default=FakeStep.error(500))
    report = await _generate(db, factory_for, make_test_gateway(providers=[broken]))
    assert report.metrics["ai_summary"]["status"] == "skipped"
    assert "## 摘要與建議" not in report.content and all(h in report.content for h in SECTIONS)

    class Exploding:
        async def complete(self, request: object) -> object:
            raise RuntimeError("boom")

    report = await _generate(db, factory_for, Exploding())  # type: ignore[arg-type]
    assert report.metrics["ai_summary"] == {"status": "failed", "reason": "AI 摘要產生失敗"}
    assert all(h in report.content for h in SECTIONS)


async def test_ai_budget_exceeded_skips(db: str, factory_for: Callable[[str], Any]) -> None:
    fake = FakeProvider([FakeStep.reply("x")])
    call_log = InMemoryCallLogStore()
    call_log.baseline = MonthlyUsage(calls=1, cost_twd=Decimal(5000))  # 已超過月預算
    gateway = make_test_gateway(providers=[fake], call_log=call_log)
    report = await _generate(db, factory_for, gateway)
    assert report.metrics["ai_summary"]["status"] == "skipped"
    assert "上限" in report.metrics["ai_summary"]["reason"]
    assert fake.requests == []


# ---- PDF ----


def test_pdf_output_is_non_empty_and_valid(tmp_path: Path) -> None:
    markdown = (
        "# 維運週報\n\n> 統計期間：2026-11-02\n\n## 關鍵指標\n\n"
        "| 指標 | 數值 |\n| --- | --- |\n| 可用性（估算） | 99.9% |\n\n"
        "- 成本：**NT$3.75** 與 `code` <b>&\n\n普通段落\n"
    )
    pdf = markdown_to_pdf(markdown, title="維運週報")
    assert pdf.startswith(b"%PDF-") and pdf.rstrip().endswith(b"%%EOF") and len(pdf) > 1500
    # 指定不存在的字型檔時退回內建字型
    assert markdown_to_pdf(markdown, title="t", font_path=str(tmp_path / "nope.ttf")).startswith(
        b"%PDF-"
    )


# ---- 排程 ----


@contextmanager
def worker_env(
    database_url: str, redis_url: str, fake: FakeProvider, *, now: datetime
) -> Iterator[None]:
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

    settings = WorkerSettings(database_url=database_url, redis_url=redis_url)
    with (
        override_runtime(settings=settings, gateway_factory=gateway_factory),
        override_ops_reports(
            clients=fake_ops_clients(prometheus=_prometheus()),
            config=OpsConfig(),
            sources=_sources(),
            now=now,
        ),
    ):
        yield


async def test_scheduled_weekly_and_monthly_generation(db: str, redis_url: str) -> None:
    await _fixture(db)
    fake = FakeProvider([FakeStep.reply("### 摘要\n本週穩定。")])
    monday = datetime(2026, 11, 9, 8, 0, tzinfo=TZ)
    with worker_env(db, redis_url, fake, now=monday):
        assert generate_weekly_report() == "generated"
        assert generate_weekly_report() == "skipped"  # 同一期間不重複
    first_of_month = datetime(2026, 12, 1, 8, 0, tzinfo=TZ)
    with worker_env(db, redis_url, fake, now=first_of_month):
        assert generate_monthly_report() == "generated"
        assert generate_monthly_report() == "skipped"

    async def work(session: AsyncSession) -> list[OpsReport]:
        rows = await session.scalars(
            select(OpsReport)
            .where(OpsReport.generated_by == "schedule")
            .order_by(OpsReport.period_start)
        )
        return list(rows)

    reports = await _run(db, work)
    by_type = {r.period_type: r for r in reports if r.title != "上週"}
    weekly, monthly = by_type["weekly"], by_type["monthly"]
    assert (weekly.period_start, weekly.period_end) == (WEEK.start, WEEK.end)
    assert weekly.generated_by == "schedule" and weekly.generated_by_user_id is None
    assert weekly.metrics["incidents"]["total"] == 5
    assert "排程自動產生" in weekly.content and "## 摘要與建議" in weekly.content
    assert weekly.title == "維運週報 2026-11-02 ～ 2026-11-08"
    assert monthly.title == "維運月報 2026 年 11 月"
    assert (monthly.period_start, monthly.period_end) == (
        local(1),
        datetime(2026, 12, 1, tzinfo=TZ).astimezone(UTC),
    )

    # AI 呼叫走 Gateway 並記在 llm_calls
    async def calls(session: AsyncSession) -> int:
        return len(
            list(await session.scalars(select(LlmCall).where(LlmCall.agent_code == "ops_report")))
        )

    assert await _run(db, calls) == 2


async def test_scheduled_generation_without_ai_provider_still_works(
    db: str, redis_url: str
) -> None:
    broken = FakeProvider(default=FakeStep.error(500))
    with worker_env(db, redis_url, broken, now=datetime(2026, 11, 9, 8, 0, tzinfo=TZ)):
        assert generate_weekly_report() == "generated"

    async def work(session: AsyncSession) -> OpsReport:
        return (
            await session.scalars(select(OpsReport).where(OpsReport.generated_by == "schedule"))
        ).one()

    report = await _run(db, work)
    assert report.metrics["ai_summary"]["status"] == "skipped"
    assert all(h in report.content for h in SECTIONS)


# ---- API ----


def _configure(
    holder: list[FastAPI], fake: FakeProvider | None = None
) -> Callable[[FastAPI], None]:
    def configure(app: FastAPI) -> None:
        app.state.ops_clients = fake_ops_clients(prometheus=_prometheus())
        app.state.ai_gateway = make_test_gateway(providers=[fake or FakeProvider()])
        holder.append(app)

    return configure


async def test_generate_list_detail_pdf_flow(db: str, make_auth_client: ClientFactory) -> None:
    await _fixture(db)
    admin = await create_user(db, roles=(IT_ADMIN,))
    fake = FakeProvider([FakeStep.reply("### 摘要\n穩定")])
    async with make_auth_client(configure=_configure([], fake)) as client:
        actor = await sign_in(client, admin)
        response = await actor.post(
            f"{REPORTS}/generate",
            {"period_type": "weekly", "period_start": "2026-11-02", "period_end": "2026-11-08"},
        )
        assert response.status_code == 201, response.text
        data = response.json()["data"]
        assert data["generated_by"] == "user" and data["generated_by_user_id"] == str(admin.id)
        assert data["title"] == "維運週報 2026-11-02 ～ 2026-11-08"
        assert data["headline"] == {
            "availability_percent": 98.958,
            "incident_total": 5,
            "cost_twd": 3.75,
            "ai_summary": "generated",
        }
        assert "## 摘要與建議" in data["content"] and data["metrics"]["incidents"]["total"] == 5
        assert data["metrics"]["capacity"]["database_size_bytes"] > 0
        # 沒給結束日期 → weekly 起日起 7 天（同一期間，再一份）
        again = await actor.post(
            f"{REPORTS}/generate",
            {"period_type": "weekly", "period_start": "2026-11-02", "ai_summary": False},
        )
        assert again.status_code == 201
        assert again.json()["data"]["headline"]["ai_summary"] == "disabled"
        assert "## 摘要與建議" not in again.json()["data"]["content"]
        assert again.json()["data"]["id"] != data["id"]

        listing = await actor.get(REPORTS)
        assert listing.status_code == 200
        body = listing.json()
        assert body["meta"]["total"] == 3  # 前一期（fixture）＋ 兩份手動
        assert "content" not in body["data"][0] and "metrics" not in body["data"][0]
        assert {r["id"] for r in body["data"]} >= {data["id"], again.json()["data"]["id"]}
        only = await actor.get(REPORTS, period_type="monthly")
        assert only.json()["meta"]["total"] == 0

        detail = await actor.get(f"{REPORTS}/{data['id']}")
        assert detail.status_code == 200 and detail.json()["data"]["content"] == data["content"]
        pdf = await actor.get(f"{REPORTS}/{data['id']}/pdf")
        assert pdf.status_code == 200
        assert pdf.headers["content-type"] == "application/pdf"
        assert "attachment" in pdf.headers["content-disposition"]
        assert pdf.content.startswith(b"%PDF-") and len(pdf.content) > 1500

        missing = str(uuid.uuid4())
        for suffix in ("", "/pdf"):
            assert (await actor.get(f"{REPORTS}/{missing}{suffix}")).status_code == 404
        assert (await actor.get(f"{REPORTS}/not-a-uuid")).status_code == 422

    async def audits(session: AsyncSession) -> int:
        rows = await session.scalars(
            select(AuditLog).where(
                AuditLog.action == "ops.report.generated", AuditLog.user_id == admin.id
            )
        )
        return len(list(rows))

    assert await _run(db, audits) == 2


@pytest.mark.parametrize(
    "body",
    [
        {"period_type": "weekly", "period_start": "2026-11-05", "period_end": "2026-11-04"},
        {"period_type": "weekly", "period_start": "2999-01-01"},
        {"period_type": "weekly", "period_start": "2024-01-01", "period_end": "2026-01-01"},
        {"period_type": "daily", "period_start": "2026-11-02"},
        {"period_type": "weekly"},
    ],
)
async def test_generate_validation(
    db: str, make_auth_client: ClientFactory, body: dict[str, Any]
) -> None:
    admin = await create_user(db, roles=(IT_ADMIN,))
    async with make_auth_client(configure=_configure([])) as client:
        actor = await sign_in(client, admin)
        assert (await actor.post(f"{REPORTS}/generate", body)).status_code == 422


@pytest.mark.parametrize(
    ("role", "read", "manage"),
    [
        (SYSTEM_ADMIN, 200, 201),
        (IT_ADMIN, 200, 201),
        (AUDITOR, 200, 403),
        (DEPARTMENT_ADMIN, 403, 403),
        (GENERAL_USER, 403, 403),
    ],
)
async def test_permission_matrix(
    db: str, make_auth_client: ClientFactory, role: str, read: int, manage: int
) -> None:
    owner = await create_user(db, roles=(IT_ADMIN,))
    account = await create_user(db, roles=(role,))
    body = {"period_type": "weekly", "period_start": "2026-11-02"}
    async with make_auth_client(configure=_configure([])) as client:
        seeded = await (await sign_in(client, owner)).post(f"{REPORTS}/generate", body)
        report_id = seeded.json()["data"]["id"]
        actor = await sign_in(client, account)
        assert (await actor.get(REPORTS)).status_code == read
        assert (await actor.get(f"{REPORTS}/{report_id}")).status_code == read
        assert (await actor.get(f"{REPORTS}/{report_id}/pdf")).status_code == read
        assert (await actor.post(f"{REPORTS}/generate", body)).status_code == manage
        for path in ("", f"/{report_id}", f"/{report_id}/pdf"):
            assert (await client.get(f"{REPORTS}{path}")).status_code == 401
        assert (await client.post(f"{REPORTS}/generate", json=body)).status_code == 401


async def test_permissions_seeded_and_role_mapping(db: str) -> None:
    from app.core.permissions import PERMISSIONS, ROLES_BY_CODE

    assert {"ops.reports.read", "ops.reports.manage"} <= set(PERMISSIONS)
    for code, read, manage in (
        (IT_ADMIN, True, True),
        (SYSTEM_ADMIN, True, True),
        (AUDITOR, True, False),
        (GENERAL_USER, False, False),
        (DEPARTMENT_ADMIN, False, False),
    ):
        perms = ROLES_BY_CODE[code].permissions
        assert ("ops.reports.read" in perms) is read
        assert ("ops.reports.manage" in perms) is manage

    from app.models import Permission

    async def stored(session: AsyncSession) -> set[str]:
        rows = await session.scalars(
            select(Permission.code).where(Permission.code.like("ops.reports.%"))
        )
        return set(rows)

    assert await _run(db, stored) == {"ops.reports.read", "ops.reports.manage"}


async def test_scheduled_unique_index_blocks_duplicates(db: str) -> None:
    from sqlalchemy.exc import IntegrityError

    def row(by: str) -> OpsReport:
        return OpsReport(
            period_type="weekly",
            period_start=WEEK.start,
            period_end=WEEK.end,
            title="t",
            content="c",
            metrics={},
            generated_by=by,
        )

    await _run(db, lambda s: _add(s, row("schedule")))
    await _run(db, lambda s: _add(s, row("user")))  # 手動可以重複
    await _run(db, lambda s: _add(s, row("user")))
    with pytest.raises(IntegrityError):
        await _run(db, lambda s: _add(s, row("schedule")))
