"""A08 自動化流程（P6-g2 #72）的節點目錄：Agent 能用的節點、參數的合法值、佔位字串。

**Agent 的白名單比平台的白名單（`app.services.automation_flows.ALLOWED_NODE_TYPES`）窄**：
不能用 Code 節點（可以發任意 HTTP 請求）、Webhook 觸發、Respond to Webhook、Set、Merge、Switch。
Agent 只描述「要做什麼」（`AGENT_NODE_TYPES` 的六種節點與語意參數），平台節點需要的 `baseUrl`、
簽章金鑰佔位、觸發節點與回報執行結果節點由 `compile.py` 補上（模型不用、也不能寫）。
api 的測試守住 `COMPILED_NODE_TYPES ⊆ ALLOWED_NODE_TYPES` 且不含 Code 節點。

外部連線（SMTP、Teams Webhook、HTTP API）的 ID 模型不知道：定義裡放
`__JB_ONE_CONNECTION_<KEY>__` 佔位，Project Owner「確認啟用」時由平台換成實際的連線 ID
（`POST /automation-flows/{id}/confirm`），沒換掉之前不能啟用。
"""

from __future__ import annotations

import re

# ---- 節點型別 ----

EVENT_TRIGGER_NODE = "n8n-nodes-jb-one.jbOneEventTrigger"
REPORT_RUN_NODE = "n8n-nodes-jb-one.jbOneReportRun"
RECIPIENTS_NODE = "n8n-nodes-jb-one.jbOneRecipients"
SEND_EMAIL_NODE = "n8n-nodes-jb-one.jbOneSendEmail"
SEND_TEAMS_NODE = "n8n-nodes-jb-one.jbOneSendTeams"
EXTERNAL_CALL_NODE = "n8n-nodes-jb-one.jbOneExternalCall"
WAIT_NODE = "n8n-nodes-base.wait"
IF_NODE = "n8n-nodes-base.if"

# 模型可以放進 `nodes` 的節點
AGENT_NODE_TYPES: tuple[str, ...] = (
    RECIPIENTS_NODE,
    SEND_EMAIL_NODE,
    SEND_TEAMS_NODE,
    EXTERNAL_CALL_NODE,
    WAIT_NODE,
    IF_NODE,
)
# 平台編譯時自動加的節點（模型不能放）
PLATFORM_NODE_TYPES: tuple[str, ...] = (EVENT_TRIGGER_NODE, REPORT_RUN_NODE)
# 編譯後的定義可能出現的全部節點型別
COMPILED_NODE_TYPES: frozenset[str] = frozenset({*AGENT_NODE_TYPES, *PLATFORM_NODE_TYPES})

# 送出、呼叫外部的「動作」節點：一條流程至少要有一個
ACTION_NODE_TYPES: frozenset[str] = frozenset(
    {SEND_EMAIL_NODE, SEND_TEAMS_NODE, EXTERNAL_CALL_NODE}
)

# 編譯時固定的節點名稱（模型的節點不能同名）
TRIGGER_NAME = "平台事件觸發"
FILTER_NAME = "篩選事件"
REPORT_NAME = "回報執行結果"
RESERVED_NAMES: frozenset[str] = frozenset({TRIGGER_NAME, FILTER_NAME, REPORT_NAME})
# `after` 指向觸發（流程的起點）
AFTER_TRIGGER = "trigger"

# ---- 參數的合法值 ----

CONNECTION_TYPES: tuple[str, ...] = ("smtp", "teams_webhook", "http")
CONNECTION_TYPE_LABELS: dict[str, str] = {
    "smtp": "SMTP 寄信連線",
    "teams_webhook": "Teams Webhook 連線",
    "http": "HTTP API 連線",
}
# 節點 → 需要的連線類型
NODE_CONNECTION_TYPE: dict[str, str] = {SEND_EMAIL_NODE: "smtp", SEND_TEAMS_NODE: "teams_webhook"}

RECIPIENT_RULES: tuple[str, ...] = (
    "applicant",
    "department_manager",
    "current_approver",
    "role",
    "app_role",
)
# `role` 規則可用的角色（Agent 不知道平台角色與使用者 ID，只開放專案角色）
PROJECT_ROLES: tuple[str, ...] = ("project:owner", "project:member")
CHANNELS: tuple[str, ...] = ("email", "teams")
WAIT_UNITS: tuple[str, ...] = ("minutes", "hours", "days")
WAIT_MAX: dict[str, int] = {"minutes": 60 * 24, "hours": 24 * 30, "days": 90}
HTTP_METHODS: tuple[str, ...] = ("GET", "POST", "PUT", "PATCH", "DELETE")
EXTERNAL_OPERATIONS: tuple[str, ...] = ("invoke", "reportExport")
REPORT_FORMATS: tuple[str, ...] = ("xlsx", "pdf")
REPORT_RANGES: tuple[str, ...] = (
    "today",
    "this_week",
    "last_week",
    "this_month",
    "last_month",
    "this_year",
    "last_year",
    "last_7_days",
    "last_30_days",
    "all",
)
ENVIRONMENTS: tuple[str, ...] = ("production", "test")
# IF 節點可以判斷的事件欄位 → 事件 payload 的路徑（應用事件的 `data`）
IF_FIELDS: dict[str, str] = {
    "to_state": "data.to_state.code",
    "from_state": "data.from_state.code",
    "transition": "data.transition.code",
    "step": "data.step.code",
}
IF_OPERATORS: tuple[str, ...] = ("equals", "not_equals")

# Metadata Runtime 送出的應用事件（要指定實體，`current_approver` 與 IF 只能用在這些事件）
APP_EVENT_PREFIXES: tuple[str, ...] = ("record.", "approval.")
SCHEDULE_TICK = "schedule.tick"


def is_app_event(event_type: str) -> bool:
    return event_type.startswith(APP_EVENT_PREFIXES)


# ---- 佔位字串（與 `app.services.automation_flows` 相同，推送到 n8n 時才替換） ----

WEBHOOK_SECRET_PLACEHOLDER = "__JB_ONE_WEBHOOK_SECRET__"  # noqa: S105 - 佔位字串，不是密碼
INTERNAL_SECRET_PLACEHOLDER = "__JB_ONE_INTERNAL_SECRET__"  # noqa: S105 - 佔位字串，不是密碼
FLOW_ID_PLACEHOLDER = "__JB_ONE_FLOW_ID__"
PLATFORM_BASE_URL = "http://api:8000"

# 外部連線 ID 的佔位：「確認啟用」時由平台換成連線 ID（`app.services.automation_flows`）
CONNECTION_PLACEHOLDER_RE = re.compile(r"__JB_ONE_CONNECTION_([A-Z][A-Z0-9_]*)__")


def connection_placeholder(key: str) -> str:
    """連線 key（小寫代碼）→ 定義裡的佔位字串。"""
    return f"__JB_ONE_CONNECTION_{key.upper()}__"


def placeholder_key(placeholder_name: str) -> str:
    """`CONNECTION_PLACEHOLDER_RE` 擷取到的名稱 → 連線 key（小寫）。"""
    return placeholder_name.lower()


# ---- 要不要跑模型：需求裡有沒有自動化的訊號 ----

# 已確認的需求文件、結構化需求或最新的使用者訊息裡出現這些詞，才呼叫模型；
# 都沒有（而且這個專案還沒有 Agent 產生的流程）時階段直接 skipped，不花 Token
SIGNAL_KEYWORDS: tuple[str, ...] = (
    "通知",
    "提醒",
    "寄送",
    "寄信",
    "寄給",
    "email",
    "e-mail",
    "郵件",
    "teams",
    "排程",
    "定期",
    "每天",
    "每日",
    "每週",
    "每周",
    "每月",
    "每年",
    "逾期",
    "到期",
    "串接",
    "外部系統",
    "api",
    "同步",
    "推播",
    "報表",
)
