"""#83 單元測試共用：最小的測試 DSL 與 `EntityTable`（不需要資料庫）。"""

from __future__ import annotations

import copy
from typing import Any

from sqlalchemy.dialects import postgresql
from sqlalchemy.sql import ClauseElement

from jb_one_dsl import ApplicationDsl, load_dsl, mvp_example
from jb_one_runtime.db import AppTarget
from jb_one_runtime.records.tables import EntityTable, build_entity_table

APP_CODE = "demo"


def item_fields() -> list[dict[str, Any]]:
    return [
        {"code": "name", "name": "名稱", "type": "string", "required": True, "max_length": 60},
        {"code": "note", "name": "備註", "type": "text", "min_length": 2, "max_length": 20},
        {"code": "qty", "name": "數量", "type": "integer", "min": 1, "max": 10},
        {"code": "free", "name": "整數", "type": "integer"},
        {"code": "price", "name": "單價", "type": "decimal", "scale": 2, "min": 0, "max": 1000},
        {"code": "ratio", "name": "比率", "type": "decimal"},
        {"code": "ok", "name": "是否", "type": "boolean"},
        {"code": "due", "name": "到期日", "type": "date"},
        {"code": "at", "name": "時間", "type": "datetime"},
        {
            "code": "kind",
            "name": "種類",
            "type": "enum",
            "options": [{"value": "a", "label": "甲"}, {"value": "b", "label": "乙"}],
        },
        {"code": "owner", "name": "負責人", "type": "user"},
        {"code": "dept", "name": "部門", "type": "department"},
        {"code": "parent", "name": "上層", "type": "reference", "entity": "item"},
        {"code": "order", "name": "順序", "type": "integer"},
        {
            "code": "code",
            "name": "代碼",
            "type": "string",
            "max_length": 8,
            "pattern": "^[A-Z]{2}-[0-9]+$",
        },
        {"code": "prio", "name": "優先", "type": "enum", "default": {"literal": "a"},
         "options": [{"value": "a", "label": "甲"}, {"value": "b", "label": "乙"}]},
        {"code": "by", "name": "指定人", "type": "user", "default": {"from": "current_user"}},
        {
            "code": "bydept",
            "name": "指定部門",
            "type": "department",
            "default": {"from": "current_user_department"},
        },
        {"code": "stamp", "name": "戳記", "type": "datetime", "default": {"from": "now"}},
        {"code": "day", "name": "日", "type": "date", "default": {"from": "today"}},
        {"code": "flag", "name": "旗標", "type": "boolean", "default": {"literal": False}},
        {"code": "uniq", "name": "唯一", "type": "string", "unique": True},
        {"code": "pair_a", "name": "組合甲", "type": "string"},
        {"code": "pair_b", "name": "組合乙", "type": "string"},
    ]  # fmt: skip


def unit_dsl_json() -> dict[str, Any]:
    dsl = copy.deepcopy(mvp_example())
    dsl["app"]["code"] = APP_CODE
    dsl["roles"].append({"code": "auditor", "name": "稽核"})
    dsl["entities"] = [
        {
            "code": "item",
            "name": "項目",
            "title_field": "name",
            "fields": item_fields(),
            "indexes": [{"fields": ["pair_a", "pair_b"], "unique": True}],
        },
        {
            "code": "plain",
            "name": "普通",
            "soft_delete": False,
            "fields": [{"code": "body", "name": "內容", "type": "string"}],
        },
    ]
    dsl["pages"] = [
        {
            "code": "item_list",
            "type": "list",
            "title": "項目",
            "entity": "item",
            "columns": ["name", "qty", "state", "created_at"],
            "filters": ["kind", "qty", "state", "ok", "owner", "created_by", "due", "at", "price"],
            "search_fields": ["name", "code"],
            "default_sort": {"field": "name", "direction": "asc"},
            "page_size": 10,
        },
        {
            "code": "item_list_staff",
            "type": "list",
            "title": "項目（資訊部）",
            "entity": "item",
            "roles": ["it_staff"],
            "columns": ["name"],
        },
        {
            "code": "plain_list",
            "type": "list",
            "title": "普通",
            "entity": "plain",
            "columns": ["body"],
        },
        {
            "code": "item_form",
            "type": "form",
            "title": "表單",
            "entity": "item",
            "sections": [{"fields": ["name"]}],
        },
    ]
    dsl["menu"] = [{"name": "項目", "page": "item_list"}]
    dsl["permissions"] = [
        {
            "role": "applicant",
            "entity": "item",
            "actions": ["create", "read", "update"],
            "scope": "own",
        },
        {"role": "auditor", "entity": "item", "actions": ["read"], "scope": "department"},
        {"role": "manager", "entity": "item", "actions": ["read"], "scope": "department_tree"},
        {
            "role": "it_staff",
            "entity": "item",
            "actions": ["read", "update", "delete"],
            "scope": "all",
        },
    ]
    dsl["approvals"] = [
        {
            "entity": "item",
            "initial_state": "draft",
            "states": [
                {"code": "draft", "name": "草稿", "editable": True},
                {"code": "done", "name": "完成", "final": True},
            ],
            "transitions": [
                {
                    "code": "finish",
                    "name": "完成",
                    "from": ["draft"],
                    "to": "done",
                    "roles": ["it_staff"],
                }
            ],
        }
    ]
    dsl["dashboards"] = []
    dsl["reports"] = []
    # 範例的 dashboard 頁、報表頁、選單項目已移除，避免引用不存在的 dashboard 與報表
    return dsl


def unit_dsl() -> ApplicationDsl:
    return load_dsl(unit_dsl_json())


def entity_table(code: str = "item") -> EntityTable:
    et = build_entity_table(unit_dsl(), AppTarget(APP_CODE), code)
    assert et is not None
    return et


def compile_pg(clause: ClauseElement) -> Any:
    """編譯成 PostgreSQL 的 SQL（參數以 `%(name)s` 呈現，值在 `.params`）。"""
    return clause.compile(dialect=postgresql.dialect())  # type: ignore[no-untyped-call]
