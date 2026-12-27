"""由 DSL 產生應用資料 API 的 OpenAPI 3.1 文件（P6-d2 #67）。

平台 api 的 `GET /api/v1/applications/{id}/openapi.json?environment=` 用這個環境**目前版本**的 DSL
呼叫 `build_openapi`；內容只描述 API 金鑰能呼叫的資料 API（`entities/{entity}/records`）。

對應規則（同時寫在 docs/APPLICATION_DSL.md「對外 API 與 OpenAPI」）：
- `servers[0].url`＝`/runtime/prod/apps/<應用代碼>`（正式）或
  `/runtime/test/apps/<應用代碼>`（測試）。
- 只列 DSL `permissions` 至少一個角色有動作的實體；每個動作對應的操作：
  `read` → 列表、明細、異動紀錄；`create` → POST；`update` → PATCH；`delete` → DELETE。
  每個操作的 `x-jb-permission` 是呼叫它需要的權限碼（`<實體>:<動作>`）。
- 欄位型別 → JSON Schema 見 `_value_schema`／`_input_schema`（與 `records.serialize`、
  `records.validation` 的格式一致）；必填且沒有預設值的欄位列在新增的 `required`。
- 列表的查詢參數：`page`、`page_size`、`sort`（可用欄位，`-` 開頭為遞減）、`q`（有 `title_field`
  才有）、`filter[<欄位>]`（等於；重複給多個值是 IN），範圍型別另有 `[gte]`、`[lte]`，文字型別另有
  `[contains]`（與 `records.query` 不指定 `list_page` 時的白名單相同）。
- 錯誤一律是 `{success: false, error: {code, message, details}}`；安全定義是
  HTTP Bearer（API 金鑰）。

產生結果只取決於 DSL、應用代碼、環境與版本號（沒有時間戳記），同樣的輸入一定得到同樣的文件
（快照測試依賴這點）。
"""

from __future__ import annotations

from typing import Any

from jb_one_dsl import ApplicationDsl
from jb_one_dsl.v1_0 import models as m
from jb_one_runtime.api_keys.codes import ACTIONS, available_permissions, permission_code
from jb_one_runtime.contracts import Environment
from jb_one_runtime.db import AppTarget
from jb_one_runtime.records.query import DEFAULT_PAGE_SIZE, MAX_PAGE, MAX_PAGE_SIZE
from jb_one_runtime.records.query import MAX_SEARCH_LENGTH as _MAX_Q
from jb_one_runtime.records.tables import (
    VALUE_SYSTEM_FIELDS,
    EntityTable,
    FieldSpec,
    build_entity_table,
)
from jb_one_runtime.records.validation import DEFAULT_DECIMAL_SCALE

OPENAPI_VERSION = "3.1.0"
ENVIRONMENT_PREFIXES: dict[Environment, str] = {
    "production": "/runtime/prod/apps",
    "test": "/runtime/test/apps",
}
ENVIRONMENT_LABELS: dict[Environment, str] = {"production": "正式環境", "test": "測試環境"}
_STRING_DEFAULT_MAX = 255
_RANGE_TYPES = frozenset({"integer", "decimal", "date", "datetime"})
_TEXT_TYPES = frozenset({"string", "text"})
_HIDDEN = frozenset({"id", "deleted_at"})
_SYSTEM_DESCRIPTIONS = {
    "state": "簽核狀態代碼（實體有簽核流程時才有值）",
    "created_by": "建立者的使用者 id（用 API 金鑰新增時是建立金鑰的人）",
    "created_department_id": "建立者當時的部門 id",
    "created_at": "建立時間（UTC）",
    "updated_at": "最後更新時間（UTC）",
}
_ERROR_STATUSES: dict[str, str] = {
    "401": "API 金鑰無效、已撤銷、已過期、不屬於這個應用或環境，或建立金鑰的使用者已停用",
    "403": "金鑰沒有這個動作的權限碼",
    "404": "實體或記錄不存在（不在範圍內的記錄也回 404）",
    "409": "記錄目前的簽核狀態不可修改或刪除",
    "422": "資料驗證失敗；`details` 逐一列出 `{field, code, message}`",
    "429": "超過金鑰的速率限制；`Retry-After` 是幾秒後可以重試",
}


def _ref(name: str) -> dict[str, str]:
    return {"$ref": f"#/components/schemas/{name}"}


def _pascal(code: str) -> str:
    return "".join(part[:1].upper() + part[1:] for part in code.split("_") if part)


def _nullable(schema: dict[str, Any]) -> dict[str, Any]:
    result = dict(schema)
    kind = result.get("type")
    if isinstance(kind, str):
        result["type"] = [kind, "null"]
    elif isinstance(kind, list) and "null" not in kind:
        result["type"] = [*kind, "null"]
    if "enum" in result:
        result["enum"] = [*result["enum"], None]
    return result


def _describe(field: m.EntityField | None, fallback: str | None = None) -> str | None:
    if field is None:
        return fallback
    return f"{field.name}：{field.description}" if field.description else field.name


def _value_schema(spec: FieldSpec) -> dict[str, Any]:
    """回應裡的值（`records.serialize.to_json`）。"""
    field = spec.field
    kind = spec.type
    schema: dict[str, Any]
    if kind in ("string", "text", "state"):
        schema = {"type": "string"}
    elif kind == "integer":
        schema = {"type": "integer", "format": "int64"}
    elif kind == "decimal":
        scale = DEFAULT_DECIMAL_SCALE
        if isinstance(field, m.DecimalField) and field.scale is not None:
            scale = field.scale
        schema = {"type": "string", "format": "decimal", "x-jb-scale": scale}
    elif kind == "boolean":
        schema = {"type": "boolean"}
    elif kind == "date":
        schema = {"type": "string", "format": "date"}
    elif kind == "datetime":
        schema = {"type": "string", "format": "date-time"}
    elif kind == "enum":
        options = field.options if isinstance(field, m.EnumField) else []
        schema = {"type": "string", "enum": [o.value for o in options]}
    else:  # reference、user、department、id
        schema = {"type": "string", "format": "uuid"}
    description = _describe(field, _SYSTEM_DESCRIPTIONS.get(spec.code))
    if kind == "enum" and isinstance(field, m.EnumField):
        labels = "、".join(f"{o.value}＝{o.label}" for o in field.options)
        description = f"{description}（{labels}）"
    if kind == "reference" and isinstance(field, m.ReferenceField):
        description = f"{description}（參照 {field.entity} 的記錄 id）"
    if description:
        schema["description"] = description
    return _nullable(schema)


def _input_schema(spec: FieldSpec) -> dict[str, Any]:
    """新增、修改的 body（`records.validation`）。"""
    field = spec.field
    schema = {k: v for k, v in _value_schema(spec).items() if k != "type" and k != "enum"}
    kind = spec.type
    if kind in _TEXT_TYPES:
        schema["type"] = "string"
        if isinstance(field, m.StringField | m.TextField):
            if field.min_length is not None:
                schema["minLength"] = field.min_length
            if field.max_length is not None:
                schema["maxLength"] = field.max_length
            elif kind == "string":
                schema["maxLength"] = _STRING_DEFAULT_MAX
        if isinstance(field, m.StringField) and field.pattern is not None:
            schema["pattern"] = field.pattern
    elif kind == "integer":
        schema["type"] = "integer"
        if isinstance(field, m.IntegerField):
            if field.min is not None:
                schema["minimum"] = field.min
            if field.max is not None:
                schema["maximum"] = field.max
    elif kind == "decimal":
        # 數字或數字字串都接受；回應一律是依 scale 補齊的字串
        schema["type"] = ["number", "string"]
        if isinstance(field, m.DecimalField):
            if field.min is not None:
                schema["minimum"] = field.min
            if field.max is not None:
                schema["maximum"] = field.max
    elif kind == "boolean":
        schema["type"] = "boolean"
    elif kind == "datetime":
        schema["type"] = "string"
        schema["description"] = f"{schema.get('description', '')}（ISO 8601，必須含時區）"
    elif kind == "enum":
        schema["type"] = "string"
        schema["enum"] = [o.value for o in field.options] if isinstance(field, m.EnumField) else []
    else:  # date、reference、user、department
        schema["type"] = "string"
    if field is None or not field.required:
        schema = _nullable(schema)
    return schema


def _required_on_create(entity: m.Entity) -> list[str]:
    return [f.code for f in entity.fields if f.required and f.default is None]


def _entity_schemas(et: EntityTable) -> dict[str, Any]:
    name = _pascal(et.code)
    values = {code: _value_schema(spec) for code, spec in et.fields.items()}
    for code in VALUE_SYSTEM_FIELDS:
        values[code] = _value_schema(et.system[code])
    display_codes = [
        code for code, spec in et.fields.items() if spec.type in {"reference", "user", "department"}
    ]
    display = {
        code: {"type": ["string", "null"], "description": "顯示名稱（看不到時是 null）"}
        for code in [*display_codes, "created_by", "created_department_id"]
    }
    create_props = {code: _input_schema(spec) for code, spec in et.fields.items()}
    create: dict[str, Any] = {
        "type": "object",
        "properties": create_props,
        "additionalProperties": False,
    }
    required = _required_on_create(et.entity)
    if required:
        create["required"] = required
    update_props = {code: _input_schema(spec) for code, spec in et.fields.items()}
    return {
        f"{name}Values": {
            "type": "object",
            "properties": values,
            "required": list(values),
        },
        f"{name}Record": {
            "type": "object",
            "description": et.entity.name,
            "properties": {
                "id": {"type": "string", "format": "uuid"},
                "values": _ref(f"{name}Values"),
                "display": {"type": "object", "properties": display},
                "actions": {
                    "type": "array",
                    "description": "這把金鑰對這筆記錄還能做的動作",
                    "items": {"type": "string", "enum": ["update", "delete"]},
                },
            },
            "required": ["id", "values", "display", "actions"],
        },
        f"{name}Create": create,
        f"{name}Update": {
            "type": "object",
            "description": "只送要改的欄位；必填欄位不可改成 null",
            "properties": update_props,
            "additionalProperties": False,
            "minProperties": 1,
        },
    }


def _common_schemas() -> dict[str, Any]:
    return {
        "Error": {
            "type": "object",
            "properties": {
                "success": {"const": False},
                "error": {
                    "type": "object",
                    "properties": {
                        "code": {"type": "string", "examples": ["VALIDATION_ERROR"]},
                        "message": {"type": "string"},
                        "details": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "field": {"type": "string"},
                                    "code": {"type": "string"},
                                    "message": {"type": "string"},
                                },
                            },
                        },
                    },
                    "required": ["code", "message", "details"],
                },
            },
            "required": ["success", "error"],
        },
        "PageMeta": {
            "type": "object",
            "properties": {
                "page": {"type": "integer"},
                "page_size": {"type": "integer"},
                "total": {"type": "integer"},
            },
            "required": ["page", "page_size", "total"],
        },
        "DeletedRecord": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "format": "uuid"},
                "deleted_at": {
                    "type": ["string", "null"],
                    "format": "date-time",
                    "description": "軟刪除的時間；實體不做軟刪除時是 null",
                },
            },
            "required": ["id", "deleted_at"],
        },
        "HistoryEntry": {
            "type": "object",
            "properties": {
                "id": {"type": "integer"},
                "action": {"type": "string", "examples": ["create", "update", "delete"]},
                "actor": {
                    "type": ["object", "null"],
                    "properties": {"id": {"type": "string"}, "name": {"type": "string"}},
                },
                "from_state": {"type": ["string", "null"]},
                "to_state": {"type": ["string", "null"]},
                "changes": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "field": {"type": "string"},
                            "from": {},
                            "to": {},
                            "from_display": {"type": ["string", "null"]},
                            "to_display": {"type": ["string", "null"]},
                        },
                    },
                },
                "comment": {"type": ["string", "null"]},
                "transition": {"type": ["object", "null"]},
                "step": {"type": ["object", "null"]},
                "created_at": {"type": "string", "format": "date-time"},
            },
        },
    }


def _envelope(data: dict[str, Any], *, meta: bool = False) -> dict[str, Any]:
    properties: dict[str, Any] = {"success": {"const": True}, "data": data}
    required = ["success", "data"]
    if meta:
        properties["meta"] = _ref("PageMeta")
        required.append("meta")
    return {
        "description": "成功",
        "content": {
            "application/json": {
                "schema": {"type": "object", "properties": properties, "required": required}
            }
        },
    }


def _errors(*statuses: str) -> dict[str, Any]:
    return {status: {"$ref": f"#/components/responses/Error{status}"} for status in statuses}


def _list_parameters(et: EntityTable) -> list[dict[str, Any]]:
    params: list[dict[str, Any]] = [
        {
            "name": "page",
            "in": "query",
            "schema": {"type": "integer", "minimum": 1, "maximum": MAX_PAGE, "default": 1},
        },
        {
            "name": "page_size",
            "in": "query",
            "schema": {
                "type": "integer",
                "minimum": 1,
                "maximum": MAX_PAGE_SIZE,
                "default": DEFAULT_PAGE_SIZE,
            },
        },
    ]
    fields: dict[str, FieldSpec] = {}
    for code in [*et.fields, *et.system]:
        spec = et.spec(code)
        if spec is None or code in _HIDDEN or (code == "state" and not et.has_state()):
            continue
        fields[code] = spec
    sortable = [*fields, *[f"-{code}" for code in fields]]
    params.append(
        {
            "name": "sort",
            "in": "query",
            "description": "排序欄位，`-` 開頭為遞減；預設 `-created_at`",
            "schema": {"type": "string", "enum": sortable},
        }
    )
    if et.entity.title_field:
        params.append(
            {
                "name": "q",
                "in": "query",
                "description": f"搜尋 `{et.entity.title_field}`（不分大小寫、部分符合）",
                "schema": {"type": "string", "maxLength": _MAX_Q},
            }
        )
    for code, spec in fields.items():
        value = {k: v for k, v in _value_schema(spec).items() if k != "description"}
        value["type"] = "string" if spec.type != "integer" else "integer"
        value.pop("x-jb-scale", None)
        if "enum" in value:
            value["enum"] = [v for v in value["enum"] if v is not None]
        if spec.type == "boolean":
            value["enum"] = ["true", "false"]
        params.append(
            {
                "name": f"filter[{code}]",
                "in": "query",
                "description": "等於；同一個參數給多次是「其中之一」",
                "style": "form",
                "explode": True,
                "schema": {"type": "array", "items": value},
            }
        )
        if spec.type in _RANGE_TYPES:
            for op, label in (("gte", "大於等於"), ("lte", "小於等於")):
                params.append(
                    {
                        "name": f"filter[{code}][{op}]",
                        "in": "query",
                        "description": label,
                        "schema": value,
                    }
                )
        if spec.type in _TEXT_TYPES:
            params.append(
                {
                    "name": f"filter[{code}][contains]",
                    "in": "query",
                    "description": "包含（不分大小寫）",
                    "schema": {"type": "string"},
                }
            )
    return params


def _operation(
    et: EntityTable, action: str, summary: str, op_id: str, **extra: Any
) -> dict[str, Any]:
    code = permission_code(et.code, action)
    return {
        "tags": [et.code],
        "summary": summary,
        "operationId": op_id,
        "description": f"需要權限碼 `{code}`。",
        "x-jb-permission": code,
        **extra,
    }


def _entity_paths(et: EntityTable, actions: list[str]) -> dict[str, Any]:
    name = _pascal(et.code)
    label = et.entity.name
    record = _ref(f"{name}Record")
    id_param = {
        "name": "record_id",
        "in": "path",
        "required": True,
        "schema": {"type": "string", "format": "uuid"},
    }
    collection: dict[str, Any] = {}
    item: dict[str, Any] = {}
    history: dict[str, Any] = {}
    if "read" in actions:
        collection["get"] = _operation(
            et,
            "read",
            f"列出{label}",
            f"list_{et.code}",
            parameters=_list_parameters(et),
            responses={
                "200": _envelope({"type": "array", "items": record}, meta=True),
                **_errors("401", "403", "404", "422", "429"),
            },
        )
        item["get"] = _operation(
            et,
            "read",
            f"取得一筆{label}",
            f"get_{et.code}",
            responses={"200": _envelope(record), **_errors("401", "403", "404", "429")},
        )
        history["get"] = _operation(
            et,
            "read",
            f"{label}的異動紀錄",
            f"history_{et.code}",
            responses={
                "200": _envelope({"type": "array", "items": _ref("HistoryEntry")}),
                **_errors("401", "403", "404", "429"),
            },
        )
    if "create" in actions:
        collection["post"] = _operation(
            et,
            "create",
            f"新增{label}",
            f"create_{et.code}",
            requestBody={
                "required": True,
                "content": {"application/json": {"schema": _ref(f"{name}Create")}},
            },
            responses={"201": _envelope(record), **_errors("401", "403", "404", "422", "429")},
        )
    if "update" in actions:
        item["patch"] = _operation(
            et,
            "update",
            f"修改{label}",
            f"update_{et.code}",
            description=f"需要權限碼 `{et.code}:update` 與 `{et.code}:read`。",
            requestBody={
                "required": True,
                "content": {"application/json": {"schema": _ref(f"{name}Update")}},
            },
            responses={
                "200": _envelope(record),
                **_errors("401", "403", "404", "409", "422", "429"),
            },
        )
    if "delete" in actions:
        item["delete"] = _operation(
            et,
            "delete",
            f"刪除{label}",
            f"delete_{et.code}",
            description=f"需要權限碼 `{et.code}:delete` 與 `{et.code}:read`。",
            responses={
                "200": _envelope(_ref("DeletedRecord")),
                **_errors("401", "403", "404", "409", "429"),
            },
        )
    paths: dict[str, Any] = {}
    base = f"/entities/{et.code}/records"
    if collection:
        paths[base] = collection
    if item:
        paths[base + "/{record_id}"] = {"parameters": [id_param], **item}
    if history:
        paths[base + "/{record_id}/history"] = {"parameters": [id_param], **history}
    return paths


def build_openapi(
    dsl: ApplicationDsl,
    *,
    app_code: str,
    app_name: str,
    environment: Environment,
    version: int,
) -> dict[str, Any]:
    target = AppTarget(app_code, environment)
    available = set(available_permissions(dsl))
    paths: dict[str, Any] = {}
    schemas: dict[str, Any] = _common_schemas()
    tags: list[dict[str, str]] = []
    for entity in dsl.entities:
        actions = [a for a in ACTIONS if permission_code(entity.code, a) in available]
        et = build_entity_table(dsl, target, entity.code)
        if not actions or et is None:
            continue
        tags.append({"name": entity.code, "description": entity.name})
        paths.update(_entity_paths(et, actions))
        schemas.update(_entity_schemas(et))
    responses = {
        f"Error{status}": {
            "description": description,
            "content": {"application/json": {"schema": _ref("Error")}},
            **(
                {
                    "headers": {
                        "Retry-After": {
                            "description": "幾秒後可以重試",
                            "schema": {"type": "integer"},
                        }
                    }
                }
                if status == "429"
                else {}
            ),
        }
        for status, description in _ERROR_STATUSES.items()
    }
    label = ENVIRONMENT_LABELS[environment]
    return {
        "openapi": OPENAPI_VERSION,
        "info": {
            "title": f"{app_name} 資料 API（{label}）",
            "version": f"v{version}",
            "description": (
                f"由應用 DSL 第 {version} 版產生。用 `Authorization: Bearer <API 金鑰>` 呼叫；"
                "金鑰只能用在建立時指定的環境，權限碼決定能呼叫哪些操作，"
                "超過金鑰的速率限制回 429（帶 `Retry-After`）。"
            ),
        },
        "servers": [
            {"url": f"{ENVIRONMENT_PREFIXES[environment]}/{app_code}", "description": label}
        ],
        "security": [{"ApiKey": []}],
        "tags": tags,
        "paths": paths,
        "components": {
            "securitySchemes": {
                "ApiKey": {
                    "type": "http",
                    "scheme": "bearer",
                    "bearerFormat": "jbk_<test|prod>_…",
                    "description": "應用程式中心 › API 分頁建立的金鑰（只在建立時顯示一次）",
                }
            },
            "schemas": schemas,
            "responses": responses,
        },
    }
