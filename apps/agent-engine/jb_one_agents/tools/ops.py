"""Maintenance Agent（A12）的唯讀查詢工具（交給模型自由呼叫）。

| 工具 | 讀什麼 | 上限 |
|---|---|---|
| `query_logs` | Loki：某個服務在一段時間內的日誌行（可加關鍵字、等級） | 最近 6 小時、200 行 |
| `query_metrics` | Prometheus：一條 PromQL 即時查詢 | 300 字、50 筆 |
| `query_task_records` | Agent 任務與執行紀錄的中繼資料（狀態、錯誤、時間、Token） | 20 筆 |
| `query_deployments` | 部署與版本紀錄（Phase 5 前回空清單） | 20 筆 |

每個工具都是：模型給的輸入先用 Pydantic 驗證並夾在上限內 → 呼叫 `MaintenanceRuntime` 的對應
方法 → 結果遮罩（Gateway 的遮罩規則）後轉成文字回給模型。runtime 背後只有日誌、指標、任務
中繼資料、部署紀錄四個來源，**沒有任何資料庫查詢工具、也讀不到正式資料**（ADR-0004）。
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from jb_one_llm import ToolDefinition

if TYPE_CHECKING:
    from jb_one_agents.agents.maintenance.base import MaintenanceRuntime

QUERY_LOGS = "query_logs"
QUERY_METRICS = "query_metrics"
QUERY_TASK_RECORDS = "query_task_records"
QUERY_DEPLOYMENTS = "query_deployments"

LOG_MAX_MINUTES = 360
LOG_DEFAULT_MINUTES = 30
LOG_MAX_LINES = 200
LOG_DEFAULT_LINES = 50
LOG_LINE_CHARS = 500
PROMQL_MAX_CHARS = 300
METRIC_MAX_SAMPLES = 50
RECORD_MAX = 20
RESULT_MAX_CHARS = 12_000
_SERVICE_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_AGENT_CODE_PATTERN = re.compile(r"^A\d{2}$")

LogLevel = Literal["debug", "info", "warning", "error", "critical"]


class ToolInputError(ValueError):
    """模型給的工具輸入不合法；訊息回給模型（tool_result is_error）。"""


class LogQueryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service: str = Field(
        description="compose 服務名稱，例如 api、worker、ops-worker、web、postgres"
    )
    contains: str | None = Field(default=None, max_length=200, description="只看含這段文字的行")
    level: LogLevel | None = Field(default=None, description="只看這個等級（api／worker 才有）")
    minutes: int = Field(default=LOG_DEFAULT_MINUTES, ge=1, le=LOG_MAX_MINUTES)
    limit: int = Field(default=LOG_DEFAULT_LINES, ge=1, le=LOG_MAX_LINES)

    @field_validator("service")
    @classmethod
    def _service(cls, value: str) -> str:
        value = value.strip().lower()
        if not _SERVICE_PATTERN.match(value):
            raise ValueError("service 只能是小寫英數字、底線與連字號（compose 服務名稱）")
        return value


class MetricQueryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    promql: str = Field(min_length=1, max_length=PROMQL_MAX_CHARS)

    @field_validator("promql")
    @classmethod
    def _single_line(cls, value: str) -> str:
        value = value.strip()
        if "\n" in value or "\r" in value:
            raise ValueError("promql 只能是一行")
        return value


class TaskRecordInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: uuid.UUID | None = Field(default=None, description="任務 id（父任務或階段）")
    agent_code: str | None = Field(default=None, description="Agent 代碼，例如 A02")
    limit: int = Field(default=10, ge=1, le=RECORD_MAX)

    @field_validator("agent_code")
    @classmethod
    def _code(cls, value: str | None) -> str | None:
        if value is not None and not _AGENT_CODE_PATTERN.match(value.strip().upper()):
            raise ValueError("agent_code 格式是 A 加兩位數字，例如 A02")
        return None if value is None else value.strip().upper()


class DeploymentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service: str | None = None
    application_id: str | None = Field(default=None, max_length=64)
    limit: int = Field(default=10, ge=1, le=RECORD_MAX)


def _schema(model: type[BaseModel]) -> dict[str, Any]:
    schema = model.model_json_schema()
    schema.pop("title", None)
    for prop in schema.get("properties", {}).values():
        prop.pop("title", None)
    return schema


QUERY_LOGS_TOOL = ToolDefinition(
    name=QUERY_LOGS,
    description=(
        "唯讀：查某個服務最近一段時間的日誌（Loki）。輸入 service（compose 服務名稱），"
        "可加 contains（關鍵字）、level、minutes（最多 360）、limit（最多 200 行）。"
    ),
    input_schema=_schema(LogQueryInput),
)
QUERY_METRICS_TOOL = ToolDefinition(
    name=QUERY_METRICS,
    description=(
        "唯讀：Prometheus 即時查詢一條 PromQL（最多 300 字），例如 "
        'up{job="worker"}、sum(rate(jb_one_http_requests_total{status=~"5.."}[5m]))。'
    ),
    input_schema=_schema(MetricQueryInput),
)
QUERY_TASK_RECORDS_TOOL = ToolDefinition(
    name=QUERY_TASK_RECORDS,
    description=(
        "唯讀：查 Agent 任務與執行紀錄的中繼資料（狀態、錯誤代碼與原因、重試、時間、Token）。"
        "給 task_id 查單一任務（含階段），或給 agent_code 查該 Agent 最近的任務。"
        "不含對話、需求或任何業務資料。"
    ),
    input_schema=_schema(TaskRecordInput),
)
QUERY_DEPLOYMENTS_TOOL = ToolDefinition(
    name=QUERY_DEPLOYMENTS,
    description="唯讀：查服務或應用最近的部署與版本紀錄（部署功能上線前會回空清單）。",
    input_schema=_schema(DeploymentInput),
)

READ_ONLY_TOOL_DEFINITIONS: tuple[ToolDefinition, ...] = (
    QUERY_LOGS_TOOL,
    QUERY_METRICS_TOOL,
    QUERY_TASK_RECORDS_TOOL,
    QUERY_DEPLOYMENTS_TOOL,
)


def _validate[M: BaseModel](model: type[M], raw: dict[str, Any]) -> M:
    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        lines = [
            f"- {'.'.join(str(p) for p in e['loc']) or '輸入'}：{e['msg']}"
            for e in exc.errors()[:10]
        ]
        raise ToolInputError("工具輸入不合法：\n" + "\n".join(lines)) from None


def _jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str, ensure_ascii=False))


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "…（已截斷）"


@dataclass(frozen=True)
class ToolResult:
    """`text` 回給模型（已遮罩、已截斷）；`count` 給執行日誌。"""

    text: str
    count: int


async def run_query_logs(rt: MaintenanceRuntime, raw: dict[str, Any]) -> ToolResult:
    query = _validate(LogQueryInput, raw)
    end = datetime.now(UTC)
    lines = await rt.query_logs(
        service=query.service,
        contains=query.contains,
        level=query.level,
        start=end - timedelta(minutes=query.minutes),
        end=end,
        limit=query.limit,
    )
    body = [
        f"{line.at.isoformat()} [{line.level or '-'}] {_clip(line.line, LOG_LINE_CHARS)}"
        for line in lines[: query.limit]
    ]
    header = f"服務 {query.service} 最近 {query.minutes} 分鐘，共 {len(body)} 行"
    return ToolResult(
        header + ("：\n" + "\n".join(body) if body else "（沒有符合的日誌）"), len(body)
    )


async def run_query_metrics(rt: MaintenanceRuntime, raw: dict[str, Any]) -> ToolResult:
    query = _validate(MetricQueryInput, raw)
    points = (await rt.query_metrics(query.promql))[:METRIC_MAX_SAMPLES]
    rows = [{"labels": p.labels, "value": p.value} for p in points]
    return ToolResult(
        f"PromQL `{query.promql}` 共 {len(rows)} 筆：\n" + json.dumps(rows, ensure_ascii=False),
        len(rows),
    )


async def run_query_task_records(rt: MaintenanceRuntime, raw: dict[str, Any]) -> ToolResult:
    query = _validate(TaskRecordInput, raw)
    if query.task_id is None and query.agent_code is None:
        raise ToolInputError("task_id 與 agent_code 至少要給一個")
    records = await rt.query_task_records(
        task_id=query.task_id, agent_code=query.agent_code, limit=query.limit
    )
    rows = [_jsonable(asdict(r)) for r in records[: query.limit]]
    return ToolResult(
        f"共 {len(rows)} 筆任務：\n" + json.dumps(rows, ensure_ascii=False), len(rows)
    )


async def run_query_deployments(rt: MaintenanceRuntime, raw: dict[str, Any]) -> ToolResult:
    query = _validate(DeploymentInput, raw)
    records = await rt.query_deployments(
        service=query.service, application_id=query.application_id, limit=query.limit
    )
    rows = [_jsonable(asdict(r)) for r in records[: query.limit]]
    if not rows:
        return ToolResult("沒有部署紀錄（部署功能上線前一律為空，不代表沒有變更）", 0)
    return ToolResult(
        f"共 {len(rows)} 筆部署：\n" + json.dumps(rows, ensure_ascii=False), len(rows)
    )


ToolRunner = Callable[["MaintenanceRuntime", dict[str, Any]], Awaitable[ToolResult]]

READ_ONLY_TOOL_RUNNERS: dict[str, ToolRunner] = {
    QUERY_LOGS: run_query_logs,
    QUERY_METRICS: run_query_metrics,
    QUERY_TASK_RECORDS: run_query_task_records,
    QUERY_DEPLOYMENTS: run_query_deployments,
}
