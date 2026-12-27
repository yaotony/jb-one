"""唯讀的 DSL Schema 查詢工具 `read_dsl_schema`（#86）。

四個 DSL Agent 的提交工具只寫頂層型別，DSL 物件的結構由模型自己呼叫這個工具查：
input `{"section": ...}`，回傳 `jb_one_dsl.json_schema()` 裡對應段落（property 或 `$defs`）與它
遞移引用的 `$defs`（JSON 文字）。純函式、沒有任何 IO；查到的只是 Schema，不含任何資料。
"""

from __future__ import annotations

import json
from typing import Any

from jb_one_dsl import json_schema
from jb_one_llm import ToolDefinition

READ_DSL_SCHEMA_TOOL_NAME = "read_dsl_schema"

# 段落 → (種類, 名稱)：property＝整份 DSL 的頂層欄位；def＝`$defs` 裡的型別
_SECTIONS: dict[str, tuple[str, str]] = {
    "app": ("property", "app"),
    "roles": ("property", "roles"),
    "menu": ("property", "menu"),
    "entities": ("property", "entities"),
    "fields": ("def", "EntityField"),
    "permissions": ("property", "permissions"),
    "pages": ("property", "pages"),
    "dashboards": ("property", "dashboards"),
    "approvals": ("property", "approvals"),
    "conditions": ("def", "Condition"),
}
DSL_SCHEMA_SECTIONS: tuple[str, ...] = tuple(_SECTIONS)

READ_DSL_SCHEMA_TOOL = ToolDefinition(
    name=READ_DSL_SCHEMA_TOOL_NAME,
    description=(
        "唯讀查詢 Application DSL 的 JSON Schema（某一段的結構與它引用的型別）。"
        "不確定欄位怎麼寫時先查，再呼叫提交工具。"
    ),
    input_schema={
        "type": "object",
        "properties": {
            "section": {
                "type": "string",
                "enum": list(DSL_SCHEMA_SECTIONS),
                "description": "要查的段落",
            }
        },
        "required": ["section"],
        "additionalProperties": False,
    },
)


def _refs(node: Any, found: set[str]) -> None:
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/$defs/"):
            found.add(ref.removeprefix("#/$defs/"))
        for value in node.values():
            _refs(value, found)
    elif isinstance(node, list):
        for item in node:
            _refs(item, found)


def read_dsl_schema(section: str) -> str:
    """回傳指定段落的 Schema（JSON 文字）；`section` 不在清單內丟 `ValueError`。"""
    if section not in _SECTIONS:
        raise ValueError(f"沒有 {section!r} 這個段落，可用：{'、'.join(DSL_SCHEMA_SECTIONS)}")
    schema = json_schema()
    defs: dict[str, Any] = schema.get("$defs", {})
    # 報表（P6-e）還不由生成流程產生（#72）：頁面與 widget 不列出 report 型別，避免模型照著寫
    for union, hidden in (("Page", "ReportPage"), ("Widget", "ReportWidget")):
        defs[union]["oneOf"] = [
            item for item in defs[union]["oneOf"] if item.get("$ref") != f"#/$defs/{hidden}"
        ]
    kind, name = _SECTIONS[section]
    root: Any = defs[name] if kind == "def" else schema["properties"][name]
    needed: set[str] = set()
    pending = [root]
    while pending:
        found: set[str] = set()
        _refs(pending.pop(), found)
        for ref in sorted(found - needed):
            needed.add(ref)
            pending.append(defs[ref])
    payload = {
        "section": section,
        "schema": root,
        "$defs": {key: defs[key] for key in defs if key in needed},
    }
    return json.dumps(payload, ensure_ascii=False)
