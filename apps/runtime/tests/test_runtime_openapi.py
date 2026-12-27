"""由 DSL 產生 OpenAPI（P6-d2 #67）：快照測試與重點規則。

快照是 `snapshots/openapi_unit_dsl.json`（單元測試 DSL、正式環境、第 7 版）。
改了產生規則要更新快照：
`UPDATE_SNAPSHOTS=1 uv run --frozen pytest ../runtime/tests/test_runtime_openapi.py`，並檢查 diff。
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

from records_dsl import APP_CODE, unit_dsl, unit_dsl_json

from jb_one_dsl import load_dsl
from jb_one_runtime.openapi import build_openapi

SNAPSHOT = Path(__file__).parent / "snapshots" / "openapi_unit_dsl.json"


def _doc(environment: Any = "production", dsl: Any = None) -> dict[str, Any]:
    return build_openapi(
        dsl or unit_dsl(),
        app_code=APP_CODE,
        app_name="示範應用",
        environment=environment,
        version=7,
    )


def test_openapi_snapshot() -> None:
    document = _doc()
    text = json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if os.environ.get("UPDATE_SNAPSHOTS") == "1":
        SNAPSHOT.write_text(text, encoding="utf-8")
    assert text == SNAPSHOT.read_text(encoding="utf-8")


def test_openapi_is_deterministic() -> None:
    assert _doc() == _doc()


def test_servers_security_and_environment() -> None:
    prod, test = _doc("production"), _doc("test")

    assert prod["openapi"] == "3.1.0"
    assert prod["servers"][0]["url"] == f"/runtime/prod/apps/{APP_CODE}"
    assert test["servers"][0]["url"] == f"/runtime/test/apps/{APP_CODE}"
    assert prod["security"] == [{"ApiKey": []}]
    assert prod["components"]["securitySchemes"]["ApiKey"]["scheme"] == "bearer"
    assert prod["info"]["version"] == "v7"


def test_operations_follow_dsl_permissions() -> None:
    paths = _doc()["paths"]
    base = "/entities/item/records"

    # plain 沒有任何角色有權限：不出現
    assert not any(path.startswith("/entities/plain") for path in paths)
    assert set(paths[base]) == {"get", "post"}
    assert {"get", "patch", "delete"} <= set(paths[base + "/{record_id}"])
    assert paths[base]["get"]["x-jb-permission"] == "item:read"
    assert paths[base]["post"]["x-jb-permission"] == "item:create"
    assert paths[base + "/{record_id}"]["delete"]["x-jb-permission"] == "item:delete"
    assert "429" in paths[base]["get"]["responses"]

    # 拿掉 delete 之後 DELETE 不見
    raw = copy.deepcopy(unit_dsl_json())
    for permission in raw["permissions"]:
        permission["actions"] = [a for a in permission["actions"] if a != "delete"]
    paths = _doc(dsl=load_dsl(raw))["paths"]
    assert "delete" not in paths[base + "/{record_id}"]


def test_field_schemas() -> None:
    schemas = _doc()["components"]["schemas"]
    create = schemas["ItemCreate"]
    props = create["properties"]

    assert create["additionalProperties"] is False
    assert create["required"] == ["name"]  # 必填且沒有預設值
    assert props["name"]["type"] == "string" and props["name"]["maxLength"] == 60
    assert props["code"]["pattern"] == "^[A-Z]{2}-[0-9]+$"
    assert props["qty"]["minimum"] == 1 and props["qty"]["maximum"] == 10
    assert props["price"]["type"] == ["number", "string", "null"]
    assert props["kind"]["enum"] == ["a", "b", None]
    assert props["owner"]["format"] == "uuid"
    values = schemas["ItemValues"]["properties"]
    assert values["price"]["type"] == ["string", "null"]  # 回應的 decimal 是字串
    assert {"state", "created_by", "created_department_id", "created_at"} <= set(values)


def test_list_parameters() -> None:
    params = {p["name"]: p for p in _doc()["paths"]["/entities/item/records"]["get"]["parameters"]}

    assert {"page", "page_size", "sort", "q"} <= set(params)
    assert "filter[qty]" in params and "filter[qty][gte]" in params
    assert "filter[name][contains]" in params
    assert "filter[id]" not in params and "filter[deleted_at]" not in params
    assert "-created_at" in params["sort"]["schema"]["enum"]
