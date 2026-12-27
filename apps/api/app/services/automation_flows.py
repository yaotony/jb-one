"""自動化流程（P6-b，#62）：定義驗證、推送到 n8n 的 workflow 組裝、權限、停用。

**流程定義**是 n8n workflow JSON 的子集（`nodes`、`connections`、`settings`）。存進資料庫前一律經過
`validate_definition`：節點型別必須在白名單（`ALLOWED_NODE_TYPES`），而且剛好一個觸發節點
（Webhook 或平台事件觸發）。資料庫只存正規化後的定義，**不含 secret**；推送時才由
`build_n8n_workflow` 注入 `N8N_WEBHOOK_SECRET`、`INTERNAL_SERVICE_SECRET`（平台節點，#63）
並把觸發節點的
webhook path 改寫成
`jb-one-flows/{flow_id}`（投遞程序把這條流程的事件副本送到這個 path）。

權限（ADR-0010）：

| 動作 | 條件 |
|---|---|
| 讀 | `automation.read`＋看得到流程所屬 Project（看不到回 404） |
| 管理（建立、修改、新版本、啟用、停用、刪除、重跑） | `automation.manage` 或 `can_write`（註） |
| 一鍵停用 Project 全部流程 | 只有 `automation.manage` |

註：`ProjectScope.can_write`＝Project 的 owner 成員，或部門範圍內的 projects.manage。

本模組不 import `event_delivery`（投遞程序反過來用 `flow_webhook_path`）。
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import or_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser
from app.core.errors import AppError
from app.models import AutomationFlow, AutomationFlowVersion, EventOutbox, Project
from app.schemas.common import ErrorCode
from app.services.project_scope import ARCHIVED, build_scope, membership_roles, visible_projects

MANAGE_PERMISSION = "automation.manage"

WEBHOOK_NODE = "n8n-nodes-base.webhook"
EVENT_TRIGGER_NODE = "n8n-nodes-jb-one.jbOneEventTrigger"
CODE_NODE = "n8n-nodes-base.code"
ALLOWED_NODE_TYPES: frozenset[str] = frozenset(
    {
        WEBHOOK_NODE,
        "n8n-nodes-base.if",
        "n8n-nodes-base.switch",
        "n8n-nodes-base.set",
        "n8n-nodes-base.wait",
        # Code 節點可以發任意 HTTP 請求，是已知風險（docs/SECURITY.md）；流程只有管理者能建立與啟用
        CODE_NODE,
        "n8n-nodes-base.noOp",
        "n8n-nodes-base.merge",
        "n8n-nodes-base.respondToWebhook",
        EVENT_TRIGGER_NODE,
        "n8n-nodes-jb-one.jbOneRecipients",
        "n8n-nodes-jb-one.jbOneSendEmail",
        "n8n-nodes-jb-one.jbOneSendTeams",
        "n8n-nodes-jb-one.jbOneExternalCall",
        "n8n-nodes-jb-one.jbOneReportRun",
    }
)
TRIGGER_NODE_TYPES: frozenset[str] = frozenset({WEBHOOK_NODE, EVENT_TRIGGER_NODE})

FLOW_WEBHOOK_PREFIX = "jb-one-flows"
# 推送時才替換的佔位字串（資料庫裡的定義只有佔位，不含真正的值）
SECRET_PLACEHOLDER = "__JB_ONE_WEBHOOK_SECRET__"  # noqa: S105 - 佔位字串，不是密碼
FLOW_ID_PLACEHOLDER = "__JB_ONE_FLOW_ID__"
# 平台節點（#63）呼叫內部 API 的簽章金鑰（INTERNAL_SERVICE_SECRET）
INTERNAL_SECRET_PLACEHOLDER = "__JB_ONE_INTERNAL_SECRET__"  # noqa: S105 - 佔位字串，不是密碼

MAX_DEFINITION_BYTES = 512 * 1024
MAX_NODES = 200
N8N_WORKFLOW_NAME_MAX = 128

# 推送到 n8n 時節點保留的欄位（credentials 一律丟掉：憑證只在 n8n 裡設定）
_NODE_KEYS = (
    "id",
    "name",
    "type",
    "typeVersion",
    "position",
    "parameters",
    "webhookId",
    "disabled",
    "notes",
    "notesInFlow",
    "executeOnce",
    "alwaysOutputData",
    "retryOnFail",
    "maxTries",
    "waitBetweenTries",
    "continueOnFail",
    "onError",
)
_SETTINGS_KEYS = (
    "executionOrder",
    "timezone",
    "executionTimeout",
    "saveDataErrorExecution",
    "saveDataSuccessExecution",
    "saveManualExecutions",
    "saveExecutionProgress",
)

_NOT_FOUND = "找不到這個自動化流程"
_FORBIDDEN = "只有專案 owner 或 IT Admin 可以管理自動化流程"
_DEFINITION_INVALID = "流程定義格式錯誤"
_TRIGGER_COUNT = "需要剛好一個觸發節點（Webhook 或平台事件觸發）"


def flow_webhook_path(flow_id: uuid.UUID | str) -> str:
    """這條流程在 n8n 的 webhook path（投遞程序送副本事件、啟用時改寫觸發節點都用它）。"""
    return f"{FLOW_WEBHOOK_PREFIX}/{flow_id}"


# ---- 定義驗證 ----


@dataclass(frozen=True)
class NormalizedDefinition:
    definition: dict[str, Any]
    node_types: list[str]


def _invalid(message: str, details: list[Any] | None = None) -> AppError:
    return AppError(422, ErrorCode.AUTOMATION_DEFINITION_INVALID, message, details=details)


def _non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def validate_definition(raw: Any) -> NormalizedDefinition:
    """驗證並正規化流程定義。

    不合格丟 422：格式錯誤 `AUTOMATION_DEFINITION_INVALID`、
    節點不在白名單 `AUTOMATION_NODE_NOT_ALLOWED`。
    """
    if not isinstance(raw, dict):
        raise _invalid(_DEFINITION_INVALID, [{"index": None, "problem": "定義必須是 JSON 物件"}])
    try:
        size = len(json.dumps(raw, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError):
        raise _invalid(_DEFINITION_INVALID, [{"index": None, "problem": "無法序列化"}]) from None
    if size > MAX_DEFINITION_BYTES:
        raise _invalid(
            _DEFINITION_INVALID,
            [{"index": None, "problem": f"定義超過 {MAX_DEFINITION_BYTES // 1024} KB"}],
        )
    nodes = raw.get("nodes")
    connections = raw.get("connections")
    problems: list[dict[str, Any]] = []
    if not isinstance(nodes, list) or not 1 <= len(nodes) <= MAX_NODES:
        problems.append({"index": None, "problem": f"nodes 必須是 1～{MAX_NODES} 個節點的陣列"})
    if not isinstance(connections, dict):
        problems.append({"index": None, "problem": "connections 必須是物件"})
    if problems:
        raise _invalid(_DEFINITION_INVALID, problems)
    assert isinstance(nodes, list)  # noqa: S101 - 上面已檢查

    seen: set[str] = set()
    for index, node in enumerate(nodes):
        if not isinstance(node, dict):
            problems.append({"index": index, "problem": "節點必須是物件"})
            continue
        if not _non_empty_str(node.get("type")):
            problems.append({"index": index, "problem": "type 必須是非空字串"})
        name = node.get("name")
        if not _non_empty_str(name):
            problems.append({"index": index, "problem": "name 必須是非空字串"})
        elif name in seen:
            problems.append({"index": index, "problem": f"節點名稱「{name}」重複"})
        else:
            seen.add(str(name))
    if problems:
        raise _invalid(_DEFINITION_INVALID, problems)

    not_allowed = [
        {"name": node["name"], "type": node["type"]}
        for node in nodes
        if node["type"] not in ALLOWED_NODE_TYPES
    ]
    # Code 節點只准 JavaScript：Python（Pyodide）有 CVE-2025-68668（任意命令執行，n8n 2.0 才修），
    # 平台固定在 1.x（ADR-0019），所以在白名單這層擋下，不靠 n8n 的設定
    not_allowed += [
        {
            "name": node["name"],
            "type": node["type"],
            "language": node["parameters"]["language"],
            "problem": "Code 節點只允許 JavaScript",
        }
        for node in nodes
        if node["type"] == CODE_NODE
        and isinstance(node.get("parameters"), dict)
        and node["parameters"].get("language") not in (None, "javaScript")
    ]
    if not_allowed:
        raise AppError(
            422,
            ErrorCode.AUTOMATION_NODE_NOT_ALLOWED,
            "流程含有不在允許清單的節點",
            details=not_allowed,
        )
    triggers = [node for node in nodes if node["type"] in TRIGGER_NODE_TYPES]
    if len(triggers) != 1:
        raise _invalid(
            _TRIGGER_COUNT, [{"index": None, "problem": f"目前有 {len(triggers)} 個觸發節點"}]
        )

    definition: dict[str, Any] = {"nodes": nodes, "connections": connections}
    settings = raw.get("settings")
    if isinstance(settings, dict):
        definition["settings"] = settings
    return NormalizedDefinition(
        definition=definition, node_types=sorted({node["type"] for node in nodes})
    )


# ---- 推送用的 workflow ----


def _replace_placeholders(value: Any, replacements: dict[str, str]) -> Any:
    if isinstance(value, str):
        for placeholder, actual in replacements.items():
            value = value.replace(placeholder, actual)
        return value
    if isinstance(value, dict):
        return {key: _replace_placeholders(item, replacements) for key, item in value.items()}
    if isinstance(value, list):
        return [_replace_placeholders(item, replacements) for item in value]
    return value


def build_n8n_workflow(
    flow: AutomationFlow,
    version: AutomationFlowVersion,
    project: Project,
    *,
    webhook_secret: str | None,
    internal_secret: str | None = None,
) -> dict[str, Any]:
    """組成送到 n8n REST API 的 workflow（只用於推送，不存資料庫）。

    secret 未設定時保留佔位字串：流程的驗章節點會一律失敗（fail-closed），不會變成不驗章；
    平台節點看到內部簽章金鑰仍是佔位字串時直接丟錯、不送出請求。
    """
    definition = version.definition
    replacements = {FLOW_ID_PLACEHOLDER: str(flow.id)}
    if webhook_secret:
        replacements[SECRET_PLACEHOLDER] = webhook_secret
    if internal_secret:
        replacements[INTERNAL_SECRET_PLACEHOLDER] = internal_secret
    nodes: list[dict[str, Any]] = []
    for raw in definition.get("nodes", []):
        node = {key: raw[key] for key in _NODE_KEYS if key in raw}
        name = str(node["name"])
        node.setdefault("id", str(uuid.uuid5(flow.id, name)))
        node.setdefault("typeVersion", 1)
        node.setdefault("position", [0, 0])
        parameters = node.get("parameters")
        node["parameters"] = dict(parameters) if isinstance(parameters, dict) else {}
        if node["type"] in TRIGGER_NODE_TYPES:
            node["parameters"]["path"] = flow_webhook_path(flow.id)
            node["parameters"]["httpMethod"] = "POST"
            node["webhookId"] = str(flow.id)
        nodes.append(_replace_placeholders(node, replacements))

    settings: dict[str, Any] = {"executionOrder": "v1"}
    raw_settings = definition.get("settings")
    if isinstance(raw_settings, dict):
        settings.update({key: raw_settings[key] for key in _SETTINGS_KEYS if key in raw_settings})
    return {
        "name": f"jb-one｜{project.name}｜{flow.name}"[:N8N_WORKFLOW_NAME_MAX],
        "nodes": nodes,
        "connections": definition.get("connections", {}),
        "settings": settings,
    }


# ---- 權限 ----


def _not_found() -> AppError:
    return AppError(404, ErrorCode.NOT_FOUND, _NOT_FOUND)


async def project_access(
    session: AsyncSession, current: CurrentUser, project_id: uuid.UUID
) -> tuple[Project, bool]:
    """看得到的 Project 與能否管理它的流程；看不到回 404（不洩漏是否存在）。"""
    scope = await build_scope(session, current)
    project = await session.scalar(visible_projects(scope).where(Project.id == project_id))
    if project is None:
        raise AppError(404, ErrorCode.NOT_FOUND, "找不到這個專案")
    role = (await membership_roles(session, scope.user_id, [project.id])).get(project.id)
    return project, current.has(MANAGE_PERMISSION) or scope.can_write(project, role)


async def load_flow_for_read(
    session: AsyncSession,
    current: CurrentUser,
    flow_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> tuple[AutomationFlow, Project, bool]:
    """流程、所屬 Project、能否管理；流程不存在或看不到 Project 都回 404。"""
    flow = await session.get(AutomationFlow, flow_id, with_for_update=for_update)
    if flow is None:
        raise _not_found()
    try:
        project, can_manage = await project_access(session, current, flow.project_id)
    except AppError:
        raise _not_found() from None
    return flow, project, can_manage


def require_manage(can_manage: bool) -> None:
    if not can_manage:
        raise AppError(403, ErrorCode.FORBIDDEN, _FORBIDDEN)


def ensure_not_archived(project: Project) -> None:
    if project.status == ARCHIVED:
        raise AppError(409, ErrorCode.CONFLICT, "已封存的專案不能變更自動化流程")


# ---- 停用 ----


async def disable_flow_locally(session: AsyncSession, flow: AutomationFlow, now: datetime) -> int:
    """平台這邊先停：狀態 disabled、清排程，尚未送出的副本事件改 failed（不 commit）。

    回傳被擋下的事件筆數。投遞程序認領中（租約未到期）的事件不動，由它回寫結果。
    """
    flow.status = "disabled"
    flow.next_run_at = None
    flow.deactivated_at = now
    result = await session.execute(
        update(EventOutbox)
        .where(
            EventOutbox.target_flow_id == flow.id,
            EventOutbox.status == "pending",
            or_(EventOutbox.locked_until.is_(None), EventOutbox.locked_until <= now),
        )
        .values(status="failed", last_error="流程已停用，未投遞", locked_until=None)
        .execution_options(synchronize_session=False)
    )
    await session.flush()
    return int(getattr(result, "rowcount", 0) or 0)
