"""Runtime 報表查詢與匯出（P6-e #66）：資料列權限、參數、筆數上限、逾時、Excel／PDF、內部介面。

組織與帳號見 `runtime_approval_helpers`：a1（P）、a2（C，P 的下層）、ax（X）是一般員工；
pm（P 主管）、tm（T 主管）有 manager 角色（範圍 department）；s1、s2（IT）有 it_staff 角色
（範圍 all）。這裡再加一位 X 部門的 manager `xm`。
"""

from __future__ import annotations

import io
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import unquote
from zoneinfo import ZoneInfo

import pytest
from openpyxl import load_workbook
from pypdf import PdfReader
from sqlalchemy.ext.asyncio import AsyncConnection

from jb_one_runtime.reports import query as report_query
from tests.application_helpers import assign_role
from tests.conftest import ClientFactory
from tests.project_helpers import create_user_in
from tests.runtime_approval_helpers import ApprovalWorld, approval_world
from tests.runtime_helpers import (
    RuntimeDb,
    internal_headers,
    runtime_client,
    runtime_db,
    user_token,
)

pytestmark = pytest.mark.integration

__all__ = ["runtime_db"]

TAIPEI = ZoneInfo("Asia/Taipei")  # 報表的日期一律以 Asia/Taipei 的日曆計算（不看執行環境的時區）
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _add_detail_report(dsl: dict[str, Any]) -> None:
    """測筆數上限與分頁用的明細報表（沒有日期參數），以及給申請人也看得到的報表。"""
    dsl["reports"].append(
        {
            "code": "all_requests",
            "name": "全部需求",
            "entity": "work_request",
            "columns": ["title", "priority", "created_by", "estimated_hours"],
            "sort": [{"by": "title", "direction": "asc"}],
            "max_rows": 3,
        }
    )


@pytest.fixture
async def world(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory
) -> AsyncIterator[ApprovalWorld]:
    async with approval_world(
        runtime_db, redis_url, make_auth_client, dsl_transform=_add_detail_report
    ) as w:
        xm = await create_user_in(runtime_db.database_url, w.departments["X"])
        await assign_role(runtime_db.database_url, w.app.application, "manager", user_id=xm.id)
        w.users["xm"] = xm
        yield w


def ok(response: Any) -> Any:
    assert response.status_code == 200, response.text
    return response.json()


def _path(world: ApprovalWorld, report: str, suffix: str = "") -> str:
    return f"/runtime/test/apps/{world.app.code}/reports/{report}{suffix}"


async def _get(world: ApprovalWorld, who: str, report: str, **params: Any) -> Any:
    return await world.client.get(_path(world, report), params=params, headers=world.headers(who))


def _table(body: dict[str, Any]) -> list[dict[str, Any]]:
    """rows 轉成 {column key: cell}，方便斷言。"""
    keys = [c["key"] for c in body["data"]["columns"]]
    return [dict(zip(keys, row, strict=True)) for row in body["data"]["rows"]]


async def _seed(world: ApprovalWorld) -> None:
    await world.create("a1", title="P 一", estimated_hours="10", priority="high")
    await world.create("a1", title="P 二", estimated_hours="5.5")
    await world.create("a2", title="C 一", estimated_hours="3")
    await world.create("ax", title="X 一", estimated_hours="8")


# ---- 查詢與資料列權限 ----


async def test_report_rows_follow_each_users_row_scope(world: ApprovalWorld) -> None:
    await _seed(world)
    p, c, x = (str(world.departments[k]) for k in ("P", "C", "X"))

    manager_p = _table(ok(await _get(world, "pm", "requests_by_department")))
    manager_x = _table(ok(await _get(world, "xm", "requests_by_department")))
    staff = _table(ok(await _get(world, "s1", "requests_by_department")))

    # 兩個部門的主管看到不同的結果（manager 範圍是 department，只看自己部門建立的單）
    assert [r["created_department_id"]["value"] for r in manager_p] == [p]
    assert manager_p[0]["total"] == {"value": 2, "label": None}
    assert manager_p[0]["hours"]["value"] == "15.5"  # decimal 依欄位 scale 1
    assert manager_p[0]["avg_hours"]["value"] == "7.8"  # 15.5 / 2 = 7.75 → scale 1
    assert manager_p[0]["created_department_id"]["label"]  # 部門名稱
    assert [r["created_department_id"]["value"] for r in manager_x] == [x]
    assert manager_x[0]["total"]["value"] == 1
    # it_staff 看全部，依件數大到小（sort total desc）
    assert staff[0]["created_department_id"]["value"] == p
    assert {r["created_department_id"]["value"] for r in staff} == {p, c, x}


async def test_report_response_shape(world: ApprovalWorld) -> None:
    await _seed(world)
    body = ok(await _get(world, "s1", "requests_by_department"))
    data, meta = body["data"], body["meta"]

    assert data["code"] == "requests_by_department"
    assert data["entity"] == {"code": "work_request", "name": "需求單"}
    assert data["kind"] == "aggregate"
    assert data["chart"] == {
        "type": "bar",
        "measure": "total",
        "category": "created_department_id",
        "series": None,
    }
    assert [(c["key"], c["kind"], c["type"]) for c in data["columns"]] == [
        ("created_department_id", "group", "department"),
        ("total", "measure", "integer"),
        ("hours", "measure", "decimal"),
        ("avg_hours", "measure", "decimal"),
    ]
    assert data["columns"][1]["aggregate"] == "count"
    params = data["parameters"]
    assert params["date_field"] == "created_at" and params["default_range"] == "this_month"
    assert params["range"] == "this_month" and params["from"] and params["to"]
    assert meta == {"total": 3, "truncated": False, "max_rows": 1000, "page": 1, "page_size": 100}


async def test_report_access_rules(world: ApprovalWorld) -> None:
    # 申請人沒有 manager／it_staff 角色：報表的 roles 擋下
    denied = await _get(world, "a1", "requests_by_department")
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "FORBIDDEN"
    missing = await _get(world, "s1", "nope")
    assert missing.status_code == 404
    # 沒有 roles 的報表大家都看得到，但仍套用讀取範圍（申請人是 own）
    await world.create("a1", title="自己的")
    await world.create("a2", title="別人的")
    rows = _table(ok(await _get(world, "a1", "all_requests")))
    assert [r["title"]["value"] for r in rows] == ["自己的"]
    # API 金鑰不能查報表
    key = await world.client.get(
        _path(world, "all_requests"), headers={"Authorization": "Bearer jbk_" + "a" * 40}
    )
    assert key.status_code == 401


async def test_date_range_and_department_parameters(world: ApprovalWorld) -> None:
    await _seed(world)
    old = await world.create("a1", title="去年的")
    last_year = datetime.now(UTC) - timedelta(days=400)
    await world.sql(
        "UPDATE <s>work_request SET created_at = $1 WHERE id = $2", last_year, uuid.UUID(old)
    )

    def total(body: dict[str, Any]) -> int:
        return sum(r["total"]["value"] for r in _table(body))

    # 預設 this_month：去年的單不算
    assert total(ok(await _get(world, "s1", "requests_by_department"))) == 4
    assert total(ok(await _get(world, "s1", "requests_by_department", range="all"))) == 5
    day = last_year.astimezone(TAIPEI).date().isoformat()
    exact = ok(await _get(world, "s1", "requests_by_department", **{"from": day, "to": day}))
    assert total(exact) == 1
    assert (
        exact["data"]["parameters"]["from"] == day and exact["data"]["parameters"]["range"] is None
    )

    # 部門參數包含下層部門：P → P＋C，不含 X
    tree = ok(
        await _get(world, "s1", "requests_by_department", department_id=str(world.departments["P"]))
    )
    assert {r["created_department_id"]["value"] for r in _table(tree)} == {
        str(world.departments["P"]),
        str(world.departments["C"]),
    }
    assert tree["data"]["parameters"]["department"]["id"] == str(world.departments["P"])
    assert tree["data"]["parameters"]["department"]["name"]

    # 部門參數不會放寬資料列範圍：pm 選 X 也看不到 X 的單
    assert (
        _table(
            ok(
                await _get(
                    world, "pm", "requests_by_department", department_id=str(world.departments["X"])
                )
            )
        )
        == []
    )

    # 日期分組：每月趨勢（今年）
    trend = _table(ok(await _get(world, "s1", "monthly_trend")))
    month = datetime.now(TAIPEI).strftime("%Y-%m")
    assert [r["created_at"]["label"] for r in trend] == [month]
    assert trend[0]["created_at"]["value"].startswith(month)


@pytest.mark.parametrize(
    ("params", "field", "code"),
    [
        ({"range": "next_week"}, "range", "invalid_value"),
        ({"range": "this_month", "from": "2026-01-01"}, "range", "invalid_value"),
        ({"from": "2026/01/01"}, "from", "invalid_value"),
        ({"from": "2026-02-01", "to": "2026-01-01"}, "from", "invalid_value"),
        ({"department_id": "not-a-uuid"}, "department_id", "invalid_value"),
        ({"department_id": str(uuid.uuid4())}, "department_id", "invalid_value"),
        ({"page_size": "5000"}, "page_size", "invalid_value"),
    ],
)
async def test_invalid_parameters_are_422(
    world: ApprovalWorld, params: dict[str, str], field: str, code: str
) -> None:
    response = await _get(world, "s1", "requests_by_department", **params)
    assert response.status_code == 422, response.text
    details = response.json()["error"]["details"]
    assert any(d["field"] == field and d["code"] == code for d in details), details


async def test_report_without_date_field_rejects_date_parameters(world: ApprovalWorld) -> None:
    response = await _get(world, "s1", "all_requests", range="this_month")
    assert response.status_code == 422
    assert response.json()["error"]["details"][0]["code"] == "unknown_field"


async def test_row_limit_and_paging(world: ApprovalWorld) -> None:
    for title in ("e", "d", "c", "b", "a"):
        await world.create("a1", title=title)

    full = ok(await _get(world, "s1", "all_requests"))
    assert [r["title"]["value"] for r in _table(full)] == ["a", "b", "c"]  # max_rows 3
    assert full["meta"]["total"] == 3 and full["meta"]["truncated"] is True
    assert full["meta"]["max_rows"] == 3
    second = ok(await _get(world, "s1", "all_requests", page="2", page_size="2"))
    assert [r["title"]["value"] for r in _table(second)] == ["c"]
    beyond = ok(await _get(world, "s1", "all_requests", page="5", page_size="2"))
    assert beyond["data"]["rows"] == []
    # 明細欄位的顯示名稱：enum 是選項名稱、user 是帳號名稱
    first = _table(full)[0]
    assert first["priority"]["label"] == "普通"
    assert first["created_by"]["value"] == str(world.users["a1"].id)
    assert first["created_by"]["label"]


async def test_statement_timeout_returns_504(
    world: ApprovalWorld, runtime_db: RuntimeDb, redis_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = report_query.fetch_rows

    async def slow(conn: AsyncConnection, stmt: Any) -> list[Any]:
        from sqlalchemy import text

        await conn.execute(text("SELECT pg_sleep(2)"))
        return await original(conn, stmt)

    monkeypatch.setattr(report_query, "fetch_rows", slow)
    async with runtime_client(
        runtime_db, redis_url, runtime_report_statement_timeout_ms=200
    ) as client:
        response = await client.get(
            _path(world, "requests_by_department"), headers=world.headers("s1")
        )
    assert response.status_code == 504, response.text
    assert response.json()["error"]["code"] == "REPORT_TIMEOUT"


# ---- 匯出 ----


async def test_export_xlsx_round_trips(world: ApprovalWorld) -> None:
    # 依標題排序、max_rows 3：其他標題都以 zz 開頭，公式那筆不論資料庫的 collation
    # （C 或 ICU，後者忽略標點）都排第一
    for index in range(4):
        await world.create("a1", title=f"zz{index}")
    await world.create("a1", title='=HYPERLINK("http://evil","x")')
    response = await world.client.get(
        _path(world, "all_requests", "/export"),
        params={"format": "xlsx"},
        headers=world.headers("s1"),
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == XLSX
    disposition = response.headers["content-disposition"]
    assert disposition.startswith('attachment; filename="all_requests_')
    assert "全部需求_" in unquote(disposition.split("filename*=UTF-8''")[1])
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-report-rows"] == "3"
    assert response.headers["x-report-truncated"] == "true"

    sheet = load_workbook(io.BytesIO(response.content)).active
    assert sheet is not None
    values = [[cell.value for cell in row] for row in sheet.iter_rows()]
    assert values[0][0] == "全部需求"
    assert any("資料超過上限 3 列" in str(row[0]) for row in values[:5])
    header_index = next(i for i, row in enumerate(values) if row[:1] == ["需求標題"])
    assert values[header_index] == ["需求標題", "優先級", "建立者", "預估工時（小時）"]
    data = values[header_index + 1 :]
    assert len(data) == 3
    # 依標題排序：= 開頭的值仍是文字，不是公式
    formula_cell = sheet.cell(row=header_index + 2, column=1)
    assert formula_cell.value == '=HYPERLINK("http://evil","x")'
    assert formula_cell.data_type == "s"
    hours = [row[3] for row in data]
    assert all(isinstance(h, (int, float)) for h in hours)


async def test_export_aggregate_xlsx_matches_query(world: ApprovalWorld) -> None:
    await _seed(world)
    queried = _table(ok(await _get(world, "s1", "requests_by_department")))
    response = await world.client.get(
        _path(world, "requests_by_department", "/export"),
        params={"format": "xlsx"},
        headers=world.headers("s1"),
    )
    sheet = load_workbook(io.BytesIO(response.content)).active
    assert sheet is not None
    values = [[cell.value for cell in row] for row in sheet.iter_rows()]
    header_index = next(i for i, row in enumerate(values) if row[:1] == ["建立部門"])
    assert values[header_index] == ["建立部門", "件數", "預估工時合計", "平均預估工時"]
    exported = values[header_index + 1 :]
    assert [row[0] for row in exported] == [r["created_department_id"]["label"] for r in queried]
    assert [row[1] for row in exported] == [r["total"]["value"] for r in queried]
    assert [float(str(row[2])) for row in exported] == [float(r["hours"]["value"]) for r in queried]
    assert any(str(row[0]).startswith("日期區間：本月") for row in values[:4])


async def test_export_pdf(world: ApprovalWorld) -> None:
    await _seed(world)
    response = await world.client.get(
        _path(world, "requests_by_department", "/export"),
        params={"format": "pdf"},
        headers=world.headers("pm"),
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/pdf"
    assert response.content.startswith(b"%PDF-")
    reader = PdfReader(io.BytesIO(response.content))
    assert len(reader.pages) >= 1
    assert reader.metadata is not None and reader.metadata.title == "各部門需求統計"


async def test_export_rules(world: ApprovalWorld, runtime_db: RuntimeDb, redis_url: str) -> None:
    bad = await world.client.get(
        _path(world, "all_requests", "/export"),
        params={"format": "csv"},
        headers=world.headers("s1"),
    )
    assert bad.status_code == 422
    denied = await world.client.get(
        _path(world, "requests_by_department", "/export"),
        params={"format": "xlsx"},
        headers=world.headers("a1"),
    )
    assert denied.status_code == 403
    await _seed(world)
    async with runtime_client(runtime_db, redis_url) as client:
        app = client._transport.app  # type: ignore[attr-defined]
        app.state.settings.runtime_report_export_max_bytes = 100
        too_large = await client.get(
            _path(world, "all_requests", "/export"),
            params={"format": "pdf"},
            headers=world.headers("s1"),
        )
    assert too_large.status_code == 413
    assert too_large.json()["error"]["code"] == "REPORT_TOO_LARGE"


# ---- Dashboard、manifest ----


async def test_dashboard_report_widget_and_manifest(world: ApprovalWorld) -> None:
    dashboard = ok(
        await world.client.get(
            f"/runtime/test/apps/{world.app.code}/dashboards/overview", headers=world.headers("pm")
        )
    )["data"]
    widget = next(w for w in dashboard["widgets"] if w["code"] == "trend")
    assert widget == {
        "code": "trend",
        "type": "report",
        "title": "每月需求趨勢",
        "report": "monthly_trend",
    }

    manager = ok(
        await world.client.get(
            f"/runtime/test/apps/{world.app.code}/manifest", headers=world.headers("pm")
        )
    )["data"]
    assert {r["code"] for r in manager["reports"]} == {
        "requests_by_department",
        "monthly_trend",
        "closed_requests",
        "all_requests",
    }
    assert "department_report" in {p["code"] for p in manager["pages"]}
    applicant = ok(
        await world.client.get(
            f"/runtime/test/apps/{world.app.code}/manifest", headers=world.headers("a1")
        )
    )["data"]
    assert [r["code"] for r in applicant["reports"]] == ["all_requests"]
    assert "department_report" not in {p["code"] for p in applicant["pages"]}


# ---- 內部介面（排程寄送） ----


def _internal_export(world: ApprovalWorld, report: str) -> str:
    return f"/runtime/internal/apps/{world.app.code}/reports/{report}/export"


async def test_internal_export_runs_as_the_given_user(world: ApprovalWorld) -> None:
    await _seed(world)
    for who, expected in (("pm", "P"), ("xm", "X")):
        response = await world.client.post(
            _internal_export(world, "requests_by_department"),
            json={
                "environment": "test",
                "user_id": str(world.users[who].id),
                "format": "xlsx",
                "range": "all",
            },
            headers=internal_headers(),
        )
        assert response.status_code == 200, response.text
        sheet = load_workbook(io.BytesIO(response.content)).active
        assert sheet is not None
        values = [[cell.value for cell in row] for row in sheet.iter_rows()]
        header_index = next(i for i, row in enumerate(values) if row[:1] == ["建立部門"])
        assert len(values[header_index + 1 :]) == 1, expected

    # 沒有報表權限的人 403；停用的人 422；沒帶內部密鑰 401
    denied = await world.client.post(
        _internal_export(world, "requests_by_department"),
        json={"environment": "test", "user_id": str(world.users["a1"].id), "format": "pdf"},
        headers=internal_headers(),
    )
    assert denied.status_code == 403
    await world.deactivate("pm")
    inactive = await world.client.post(
        _internal_export(world, "requests_by_department"),
        json={"environment": "test", "user_id": str(world.users["pm"].id), "format": "pdf"},
        headers=internal_headers(),
    )
    assert inactive.status_code == 422
    unauthorized = await world.client.post(
        _internal_export(world, "requests_by_department"),
        json={"environment": "test", "user_id": str(world.users["s1"].id), "format": "pdf"},
        headers=user_token(world.users["s1"].id),
    )
    assert unauthorized.status_code == 401


async def test_internal_role_members(world: ApprovalWorld) -> None:
    response = await world.client.get(
        f"/runtime/internal/apps/{world.app.code}/roles/manager/members",
        params={"environment": "test"},
        headers=internal_headers(),
    )
    data = ok(response)["data"]
    assert set(data["user_ids"]) == {str(world.users[k].id) for k in ("pm", "tm", "xm")}
    assert data["truncated"] is False
    missing = await world.client.get(
        f"/runtime/internal/apps/{world.app.code}/roles/nobody/members",
        params={"environment": "test"},
        headers=internal_headers(),
    )
    assert missing.status_code == 404
