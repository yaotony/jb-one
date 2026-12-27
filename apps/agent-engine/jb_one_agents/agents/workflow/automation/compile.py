"""流程規格 → n8n workflow 定義（P6-g2 #72）。純函式、結果固定（同樣的規格編出同樣的 JSON）。

編出來的定義就是 `automation_flows` 版本的 `definition`（`nodes`、`connections`、`settings`），
推送到 n8n 前還會經過 `app.services.automation_flows.validate_definition`（白名單、剛好一個觸發）
與 `build_n8n_workflow`（替換佔位字串、改寫 webhook path）：

    平台事件觸發（jbOneEventTrigger，驗章與去重）
      →［應用事件才有］篩選事件（IF：實體代碼、環境）
      → 模型的節點圖（依 after／branch 連接）
      → 回報執行結果（jbOneReportRun；每個葉節點都接到這裡）

平台節點的固定參數（`baseUrl`、`internalSecret`、`secret`、`flowId`）一律在這裡補，模型不寫；
外部連線 ID 用 `catalog.connection_placeholder(key)` 佔位，「確認啟用」時才換成實際的連線。

IF 節點用 n8n 1.x 的 typeVersion 2 格式、Wait 節點用 typeVersion 1.1（`resume=timeInterval`）；
這兩個節點的參數格式沒有在真的 n8n 上跑過，見 PR 的 NEEDS_VERIFY。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from typing import Any

from jb_one_agents.agents.workflow.automation import catalog as c

_X_STEP = 260
_Y_STEP = 160
_NAMESPACE = uuid.UUID("5d3c1f0e-7a2b-4c6d-9e8f-0a1b2c3d4e5f")


def _platform(params: dict[str, Any]) -> dict[str, Any]:
    return {
        **params,
        "baseUrl": c.PLATFORM_BASE_URL,
        "internalSecret": c.INTERNAL_SECRET_PLACEHOLDER,
    }


def _condition(
    flow_key: str, node: str, index: int, left: str, right: str, op: str
) -> dict[str, Any]:
    return {
        "id": str(uuid.uuid5(_NAMESPACE, f"{flow_key}:{node}:{index}")),
        "leftValue": "={{ $json." + left + " }}",
        "rightValue": right,
        "operator": {"type": "string", "operation": op},
    }


def _if_parameters(conditions: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "conditions": {
            "options": {"caseSensitive": True, "leftValue": "", "typeValidation": "loose"},
            "conditions": conditions,
            "combinator": "and",
        },
        "options": {},
    }


def _rule(rule: Mapping[str, Any], *, app_code: str, environment: str) -> dict[str, Any]:
    kind = str(rule.get("type"))
    if kind == "role":
        return {"type": "role", "roleCode": str(rule.get("role"))}
    if kind == "app_role":
        return {
            "type": "app_role",
            "applicationCode": app_code,
            "appEnvironment": environment,
            "roleCode": str(rule.get("role")),
        }
    return {"type": kind}


def _node_parameters(
    node: Mapping[str, Any],
    *,
    app_code: str,
    environment: str,
    flow_key: str,
    exports_report: bool,
) -> tuple[dict[str, Any], float]:
    """(n8n 參數, typeVersion)。"""
    kind = str(node.get("type"))
    params: Mapping[str, Any] = node.get("parameters") or {}
    if kind == c.RECIPIENTS_NODE:
        rules = [
            _rule(r, app_code=app_code, environment=environment)
            for r in params.get("rules") or []
            if isinstance(r, Mapping)
        ]
        channels = list(params.get("channels") or ["email"])
        return _platform({"rules": {"rule": rules}, "channels": channels}), 1
    if kind in (c.SEND_EMAIL_NODE, c.SEND_TEAMS_NODE):
        out: dict[str, Any] = {
            "connectionId": c.connection_placeholder(str(params.get("connection")))
        }
        if kind == c.SEND_EMAIL_NODE and exports_report:
            # 匯出報表節點輸出的附件 ID（只能寄給匯出時的檢視者本人，見 n8n README）
            out["attachments"] = "={{ $json.attachments }}"
        return _platform(out), 1
    if kind == c.EXTERNAL_CALL_NODE:
        if params.get("operation") == "reportExport":
            return (
                _platform(
                    {
                        "operation": "reportExport",
                        "applicationCode": app_code,
                        "appEnvironment": environment,
                        "report": str(params.get("report")),
                        "format": str(params.get("format") or "xlsx"),
                        "range": str(params.get("range") or ""),
                        "userId": "={{ $json.recipient.user_id }}",
                        "projectId": "={{ $json.project_id }}",
                    }
                ),
                1,
            )
        body = params.get("body")
        return (
            _platform(
                {
                    "operation": "invoke",
                    "connectionId": c.connection_placeholder(str(params.get("connection"))),
                    "method": str(params.get("method") or "GET"),
                    "path": str(params.get("path") or "/"),
                    "query": json.dumps(
                        params.get("query") or {}, ensure_ascii=False, sort_keys=True
                    ),
                    "body": json.dumps(body, ensure_ascii=False, sort_keys=True) if body else "",
                }
            ),
            1,
        )
    if kind == c.WAIT_NODE:
        return (
            {
                "resume": "timeInterval",
                "amount": int(params.get("amount") or 1),
                "unit": str(params.get("unit")),
            },
            1.1,
        )
    if kind == c.IF_NODE:
        field = c.IF_FIELDS[str(params.get("field"))]
        op = "notEquals" if params.get("op") == "not_equals" else "equals"
        name = str(node.get("name"))
        return _if_parameters(
            [_condition(flow_key, name, 0, field, str(params.get("value")), op)]
        ), 2
    raise ValueError(f"不支援的節點型別 {kind!r}")  # 驗證過的規格不會走到這裡


def compile_flow(spec: Mapping[str, Any], *, app_code: str) -> dict[str, Any]:
    """`FlowSpec`（dict，已通過 `flow_issues`）→ n8n workflow 定義。"""
    flow_key = str(spec.get("key"))
    trigger: Mapping[str, Any] = spec.get("trigger") or {}
    event = str(trigger.get("event_type"))
    environment = str(trigger.get("environment") or "production")
    nodes_in: list[Mapping[str, Any]] = [
        n for n in spec.get("nodes") or [] if isinstance(n, Mapping)
    ]

    # 每個模型節點的父節點與分支（after 不填＝上一個節點）
    parents: dict[str, tuple[str, int]] = {}
    previous = c.AFTER_TRIGGER
    types: dict[str, str] = {}
    for node in nodes_in:
        name = str(node.get("name"))
        after = str(node.get("after") or previous)
        parents[name] = (after, 1 if node.get("branch") == "false" else 0)
        types[name] = str(node.get("type"))
        previous = name

    by_name = {str(n.get("name")): n for n in nodes_in}

    def exports_report(name: str) -> bool:
        return any(
            (by_name[a].get("parameters") or {}).get("operation") == "reportExport"
            and types[a] == c.EXTERNAL_CALL_NODE
            for a in _lineage(name, parents)
        )

    out_nodes: list[dict[str, Any]] = [
        {
            "name": c.TRIGGER_NAME,
            "type": c.EVENT_TRIGGER_NODE,
            "typeVersion": 1,
            "position": [0, 0],
            "parameters": {"path": "jb-one-event", "secret": c.WEBHOOK_SECRET_PLACEHOLDER},
        }
    ]
    connections: dict[str, dict[str, list[list[dict[str, Any]]]]] = {}

    def link(source: str, output: int, target: str) -> None:
        outputs = connections.setdefault(source, {"main": []})["main"]
        while len(outputs) <= output:
            outputs.append([])
        outputs[output].append({"node": target, "type": "main", "index": 0})

    root, root_depth = c.TRIGGER_NAME, 1
    if c.is_app_event(event):
        out_nodes.append(
            {
                "name": c.FILTER_NAME,
                "type": c.IF_NODE,
                "typeVersion": 2,
                "position": [_X_STEP, 0],
                "parameters": _if_parameters(
                    [
                        _condition(
                            flow_key,
                            c.FILTER_NAME,
                            0,
                            "data.entity.code",
                            str(trigger.get("entity")),
                            "equals",
                        ),
                        _condition(
                            flow_key, c.FILTER_NAME, 1, "data.environment", environment, "equals"
                        ),
                    ]
                ),
            }
        )
        link(c.TRIGGER_NAME, 0, c.FILTER_NAME)
        root, root_depth = c.FILTER_NAME, 2

    depth: dict[str, int] = {}
    rows: dict[int, int] = {}
    children: dict[str, int] = {}
    for node in nodes_in:
        name = str(node.get("name"))
        parent, output = parents[name]
        source = root if parent == c.AFTER_TRIGGER else parent
        level = root_depth if parent == c.AFTER_TRIGGER else depth[parent] + 1
        depth[name] = level
        row = rows.get(level, 0)
        rows[level] = row + 1
        children[source] = children.get(source, 0) + 1
        params, version = _node_parameters(
            node,
            app_code=app_code,
            environment=environment,
            flow_key=flow_key,
            exports_report=exports_report(name),
        )
        out_nodes.append(
            {
                "name": name,
                "type": types[name],
                "typeVersion": version,
                "position": [level * _X_STEP, row * _Y_STEP],
                "parameters": params,
            }
        )
        link(source, output if parent != c.AFTER_TRIGGER else 0, name)

    leaves = [str(n.get("name")) for n in nodes_in if str(n.get("name")) not in children]
    last = max(depth.values(), default=root_depth) + 1
    out_nodes.append(
        {
            "name": c.REPORT_NAME,
            "type": c.REPORT_RUN_NODE,
            "typeVersion": 1,
            "position": [last * _X_STEP, 0],
            "parameters": {
                "status": "succeeded",
                "secret": c.WEBHOOK_SECRET_PLACEHOLDER,
                "flowId": c.FLOW_ID_PLACEHOLDER,
                "eventId": "={{ $('" + c.TRIGGER_NAME + "').first().json.event_id }}",
                "baseUrl": c.PLATFORM_BASE_URL,
            },
        }
    )
    for leaf in leaves:
        link(leaf, 0, c.REPORT_NAME)
    return {
        "nodes": out_nodes,
        "connections": connections,
        "settings": {"executionOrder": "v1", "timezone": "Asia/Taipei"},
    }


def _lineage(name: str, parents: Mapping[str, tuple[str, int]]) -> set[str]:
    """節點的所有祖先名稱（不含觸發）。"""
    found: set[str] = set()
    current = parents.get(name, (c.AFTER_TRIGGER, 0))[0]
    while current != c.AFTER_TRIGGER and current in parents and current not in found:
        found.add(current)
        current = parents[current][0]
    return found


def node_count(definition: Mapping[str, Any]) -> int:
    return len(definition.get("nodes") or [])
