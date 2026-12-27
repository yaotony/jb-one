"""A08 自動化流程（P6-g2 #72）的驗證：白名單、觸發、收件人規則、DSL 引用、節點圖。

`flow_issues()` 在 Pydantic 結構驗證之後跑，回 `ValidationIssue`（JSON 路徑、代碼、訊息），
不合格時由提交迴圈帶回給模型重交（`generation.core.submit_loop`）。純函式、沒有 IO。

錯誤代碼：

- `automation.node_not_allowed`：節點型別不在 Agent 白名單（Code、Webhook 等平台允許的也不行）
- `automation.platform_node`：把觸發、回報節點放進 nodes（由平台自動加）
- `automation.unknown_event`：觸發事件型別不在平台登記的事件
- `automation.entity`：應用事件沒指定實體、實體不在 DSL、非應用事件指定實體
- `automation.cron`：`schedule.tick` 沒有 cron、其他事件有 cron、cron 格式不對
- `automation.recipients`：未知規則、users、role 不是專案角色、應用角色不在 DSL、
  目前簽核人用在非應用事件
- `automation.condition`：IF 的欄位或值不在 DSL（狀態、動作、簽核關卡）
- `automation.report`：報表代碼不在 DSL
- `automation.connection`：引用不存在或類型不對的連線、宣告了沒用到的連線
- `automation.graph`：名稱重複或保留字、after 找不到、branch 與 IF 不符、送出前沒有收件人、
  沒有任何動作
- `automation.parameters`：參數格式（等待時間、HTTP 方法、路徑…）
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from jb_one_agents.agents.workflow.automation import catalog as c
from jb_one_agents.agents.workflow.automation.ports import AutomationInputs
from jb_one_dsl import ValidationIssue

_CRON_FIELD = re.compile(r"^(\*|\d+(-\d+)?)(/\d+)?(,(\*|\d+(-\d+)?)(/\d+)?)*$")
# 分、時、日、月、週的範圍（週：0～7，0 與 7 都是週日）
_CRON_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
_CODE = re.compile(r"^[a-z][a-z0-9_]*$")


def cron_problem(expr: str) -> str | None:
    """5 欄位的數字 cron；不接受 `@daily`、英文月份或秒欄位（與平台的 `normalize_cron` 一致）。"""
    parts = expr.split()
    if len(parts) != 5:
        return "cron 要剛好 5 個欄位（分 時 日 月 週），例如 0 8 * * 1"
    for part, (low, high) in zip(parts, _CRON_RANGES, strict=True):
        if not _CRON_FIELD.match(part):
            return f"cron 欄位 {part!r} 只能用數字、*、-、/、,"
        for number in re.findall(r"\d+", part.split("/")[0]):
            if not low <= int(number) <= high:
                return f"cron 欄位 {part!r} 超出範圍 {low}～{high}"
    return None


@dataclass
class DslIndex:
    """DSL 裡流程會引用到的代碼。"""

    entities: set[str] = field(default_factory=set)
    roles: set[str] = field(default_factory=set)
    reports: set[str] = field(default_factory=set)
    # 實體 → IF 欄位 → 合法值
    values: dict[str, dict[str, set[str]]] = field(default_factory=dict)

    @classmethod
    def of(cls, dsl: Mapping[str, Any]) -> DslIndex:
        def codes(key: str) -> set[str]:
            items = dsl.get(key)
            return {
                str(i.get("code")) for i in items or [] if isinstance(i, dict) and i.get("code")
            }

        index = cls(entities=codes("entities"), roles=codes("roles"), reports=codes("reports"))
        for approval in dsl.get("approvals") or []:
            if not isinstance(approval, dict):
                continue
            states = {str(s.get("code")) for s in approval.get("states") or []}
            transitions = [t for t in approval.get("transitions") or [] if isinstance(t, dict)]
            steps = {str(s.get("code")) for t in transitions for s in t.get("steps") or []}
            index.values[str(approval.get("entity"))] = {
                "to_state": states,
                "from_state": states,
                "transition": {str(t.get("code")) for t in transitions},
                "step": steps,
            }
        return index


class _Issues:
    def __init__(self) -> None:
        self.items: list[ValidationIssue] = []

    def add(self, path: str, code: str, message: str) -> None:
        self.items.append(ValidationIssue(path, code, message))


def _join(values: Any) -> str:
    return "、".join(sorted(str(v) for v in values)) or "（無）"


def _check_trigger(
    out: _Issues, base: str, trigger: Mapping[str, Any], inputs: AutomationInputs, dsl: DslIndex
) -> None:
    event = str(trigger.get("event_type") or "")
    codes = [code for code, _ in inputs.event_types]
    if event not in codes:
        out.add(
            f"{base}.event_type",
            "automation.unknown_event",
            f"不支援的觸發事件型別 {event!r}，只能用：{'、'.join(codes)}",
        )
    entity = trigger.get("entity")
    if c.is_app_event(event):
        if not entity:
            out.add(f"{base}.entity", "automation.entity", f"{event} 事件要指定實體（entity）")
        elif entity not in dsl.entities:
            out.add(
                f"{base}.entity",
                "automation.entity",
                f"實體 {entity!r} 不在應用定義裡，可用：{_join(dsl.entities)}",
            )
    elif entity:
        out.add(
            f"{base}.entity",
            "automation.entity",
            f"{event} 不是應用事件，不能指定實體（entity 留空）",
        )
    cron = trigger.get("cron")
    if event == c.SCHEDULE_TICK:
        if not cron:
            out.add(f"{base}.cron", "automation.cron", "schedule.tick 要填 cron（5 欄位）")
        else:
            problem = cron_problem(str(cron))
            if problem:
                out.add(f"{base}.cron", "automation.cron", problem)
    elif cron:
        out.add(f"{base}.cron", "automation.cron", "只有 schedule.tick 可以設定 cron")


def _check_recipients(
    out: _Issues, base: str, params: Mapping[str, Any], event: str, dsl: DslIndex
) -> None:
    rules = params.get("rules")
    if not isinstance(rules, list) or not rules:
        out.add(f"{base}.rules", "automation.recipients", "收件人解析要有至少一條規則（rules）")
        return
    for k, rule in enumerate(rules):
        path = f"{base}.rules[{k}]"
        if not isinstance(rule, dict):
            out.add(path, "automation.recipients", "規則要是物件 {type, role?}")
            continue
        kind = rule.get("type")
        if kind == "users":
            out.add(
                f"{path}.type",
                "automation.recipients",
                "Agent 不能指定個別使用者（users）；改用角色，或在 manual_inputs 說明要人工指定",
            )
            continue
        if kind not in c.RECIPIENT_RULES:
            out.add(
                f"{path}.type",
                "automation.recipients",
                f"未知的收件人規則 {kind!r}，可用：{'、'.join(c.RECIPIENT_RULES)}",
            )
            continue
        role = rule.get("role")
        if kind == "role" and role not in c.PROJECT_ROLES:
            out.add(
                f"{path}.role",
                "automation.recipients",
                f"role 規則只能用專案角色：{'、'.join(c.PROJECT_ROLES)}（應用的角色請用 app_role）",
            )
        elif kind == "app_role" and role not in dsl.roles:
            out.add(
                f"{path}.role",
                "automation.recipients",
                f"應用角色 {role!r} 不在應用定義裡，可用：{_join(dsl.roles)}",
            )
        elif kind not in ("role", "app_role") and role is not None:
            out.add(f"{path}.role", "automation.recipients", f"{kind} 規則不需要 role")
        if kind == "current_approver" and not c.is_app_event(event):
            out.add(
                f"{path}.type",
                "automation.recipients",
                "目前簽核人（current_approver）只能用在 record.*／approval.* 事件",
            )
    channels = params.get("channels", ["email"])
    if (
        not isinstance(channels, list)
        or not channels
        or any(ch not in c.CHANNELS for ch in channels)
    ):
        out.add(f"{base}.channels", "automation.parameters", "channels 只能是 email、teams 的組合")
    extra = set(params) - {"rules", "channels"}
    if extra:
        out.add(base, "automation.parameters", f"收件人解析不認得的參數：{_join(extra)}")


def _check_connection(
    out: _Issues,
    path: str,
    key: Any,
    wanted: str,
    connections: Mapping[str, str],
) -> None:
    if not isinstance(key, str) or key not in connections:
        out.add(
            path,
            "automation.connection",
            f"要引用這條流程 connections 裡的連線 key（類型 {wanted}），"
            f"目前有：{_join(connections)}",
        )
    elif connections[key] != wanted:
        out.add(
            path,
            "automation.connection",
            f"連線 {key!r} 的類型是 {connections[key]}，這個節點需要 {wanted}",
        )


def _check_external(
    out: _Issues,
    base: str,
    params: Mapping[str, Any],
    connections: Mapping[str, str],
    dsl: DslIndex,
) -> str:
    operation = params.get("operation", "invoke")
    if operation not in c.EXTERNAL_OPERATIONS:
        out.add(
            f"{base}.operation",
            "automation.parameters",
            f"operation 只能是 {'、'.join(c.EXTERNAL_OPERATIONS)}",
        )
        return str(operation)
    if operation == "reportExport":
        allowed = {"operation", "report", "format", "range"}
        report = params.get("report")
        if report not in dsl.reports:
            out.add(
                f"{base}.report",
                "automation.report",
                f"報表 {report!r} 不在應用定義裡，可用：{_join(dsl.reports)}",
            )
        if params.get("format", "xlsx") not in c.REPORT_FORMATS:
            out.add(f"{base}.format", "automation.parameters", "format 只能是 xlsx 或 pdf")
        if params.get("range") not in (None, *c.REPORT_RANGES):
            out.add(
                f"{base}.range",
                "automation.parameters",
                f"range 只能是 {'、'.join(c.REPORT_RANGES)}（不填＝報表預設）",
            )
    else:
        allowed = {"operation", "connection", "method", "path", "query", "body"}
        _check_connection(out, f"{base}.connection", params.get("connection"), "http", connections)
        if params.get("method", "GET") not in c.HTTP_METHODS:
            out.add(
                f"{base}.method",
                "automation.parameters",
                f"method 只能是 {'、'.join(c.HTTP_METHODS)}",
            )
        path = params.get("path", "/")
        if not isinstance(path, str) or not path.startswith("/") or "://" in path:
            out.add(
                f"{base}.path",
                "automation.parameters",
                "path 是連線 base URL 之後的路徑，要以 / 開頭（不能寫完整網址）",
            )
        for key in ("query", "body"):
            if key in params and not isinstance(params[key], dict):
                out.add(f"{base}.{key}", "automation.parameters", f"{key} 要是 JSON 物件")
    extra = set(params) - allowed
    if extra:
        out.add(base, "automation.parameters", f"不認得的參數：{_join(extra)}")
    return str(operation)


def _check_wait(out: _Issues, base: str, params: Mapping[str, Any]) -> None:
    unit = params.get("unit")
    amount = params.get("amount")
    if unit not in c.WAIT_UNITS:
        out.add(f"{base}.unit", "automation.parameters", "unit 只能是 minutes、hours、days")
        return
    if (
        not isinstance(amount, int)
        or isinstance(amount, bool)
        or not 1 <= amount <= c.WAIT_MAX[unit]
    ):
        out.add(
            f"{base}.amount",
            "automation.parameters",
            f"amount 要是 1～{c.WAIT_MAX[unit]} 的整數（{unit}）",
        )
    extra = set(params) - {"amount", "unit"}
    if extra:
        out.add(base, "automation.parameters", f"等待節點不認得的參數：{_join(extra)}")


def _check_if(
    out: _Issues, base: str, params: Mapping[str, Any], trigger: Mapping[str, Any], dsl: DslIndex
) -> None:
    event = str(trigger.get("event_type") or "")
    if not c.is_app_event(event):
        out.add(base, "automation.condition", "IF 條件只能用在 record.*／approval.* 事件")
        return
    field_name = params.get("field")
    if field_name not in c.IF_FIELDS:
        out.add(
            f"{base}.field",
            "automation.condition",
            f"field 只能是 {'、'.join(c.IF_FIELDS)}",
        )
        return
    if params.get("op", "equals") not in c.IF_OPERATORS:
        out.add(f"{base}.op", "automation.condition", "op 只能是 equals 或 not_equals")
    allowed = dsl.values.get(str(trigger.get("entity")), {}).get(str(field_name), set())
    value = params.get("value")
    if value not in allowed:
        out.add(
            f"{base}.value",
            "automation.condition",
            f"{field_name} 的值 {value!r} 不在實體 {trigger.get('entity')!r} 的簽核定義裡，"
            f"可用：{_join(allowed)}",
        )
    extra = set(params) - {"field", "op", "value"}
    if extra:
        out.add(base, "automation.parameters", f"IF 節點不認得的參數：{_join(extra)}")


def _check_flow(
    out: _Issues, base: str, flow: Mapping[str, Any], inputs: AutomationInputs, dsl: DslIndex
) -> None:
    trigger = flow.get("trigger") or {}
    _check_trigger(out, f"{base}.trigger", trigger, inputs, dsl)
    event = str(trigger.get("event_type") or "")

    connections: dict[str, str] = {}
    for k, need in enumerate(flow.get("connections") or []):
        key = str(need.get("key"))
        if key in connections:
            out.add(f"{base}.connections[{k}].key", "automation.connection", f"連線 {key!r} 重複")
        connections[key] = str(need.get("type"))

    # 節點圖：name → (型別, 祖先型別集合)
    seen: dict[str, tuple[str, set[str]]] = {}
    previous = c.AFTER_TRIGGER
    has_action = False
    used_connections: set[str] = set()
    for k, node in enumerate(flow.get("nodes") or []):
        path = f"{base}.nodes[{k}]"
        name = str(node.get("name"))
        kind = str(node.get("type"))
        params: Mapping[str, Any] = node.get("parameters") or {}
        if name in c.RESERVED_NAMES or name == c.AFTER_TRIGGER:
            out.add(f"{path}.name", "automation.graph", f"節點名稱 {name!r} 是平台保留的，請換一個")
        elif name in seen:
            out.add(f"{path}.name", "automation.graph", f"節點名稱 {name!r} 重複")
        # 型別白名單
        if kind in c.PLATFORM_NODE_TYPES:
            out.add(
                f"{path}.type",
                "automation.platform_node",
                f"{kind} 由平台自動加入（觸發與回報執行結果），不要放進 nodes",
            )
        elif kind not in c.AGENT_NODE_TYPES:
            out.add(
                f"{path}.type",
                "automation.node_not_allowed",
                f"節點型別 {kind!r} 不在 Agent 可用的白名單，"
                f"只能用：{'、'.join(c.AGENT_NODE_TYPES)}"
                "（不能用 Code、HTTP Request、Webhook 等節點；呼叫外部系統用 jbOneExternalCall）",
            )
        # 接在哪裡
        after = node.get("after") or previous
        ancestors: set[str] = set()
        if after == c.AFTER_TRIGGER:
            parent_type = None
        elif after in seen:
            parent_type, parent_ancestors = seen[after]
            ancestors = {parent_type, *parent_ancestors}
        else:
            out.add(
                f"{path}.after",
                "automation.graph",
                f"after 要是前面出現過的節點名稱或 trigger，找不到 {after!r}",
            )
            parent_type = None
        branch = node.get("branch")
        if parent_type == c.IF_NODE and branch is None:
            out.add(
                f"{path}.branch", "automation.graph", "接在 IF 節點後面要指定 branch（true／false）"
            )
        elif parent_type != c.IF_NODE and branch is not None:
            out.add(f"{path}.branch", "automation.graph", "只有接在 IF 節點後面才能指定 branch")
        # 參數
        pbase = f"{path}.parameters"
        if kind == c.RECIPIENTS_NODE:
            if c.RECIPIENTS_NODE in ancestors:
                out.add(
                    path,
                    "automation.graph",
                    "收件人解析不能接在另一個收件人解析後面（它要讀觸發事件）；"
                    "要通知不同對象請從觸發或等待節點另開一條分支",
                )
            _check_recipients(out, pbase, params, event, dsl)
        elif kind in (c.SEND_EMAIL_NODE, c.SEND_TEAMS_NODE):
            has_action = True
            if c.RECIPIENTS_NODE not in ancestors:
                out.add(path, "automation.graph", "送 Email／Teams 前面要先有收件人解析節點")
            wanted = c.NODE_CONNECTION_TYPE[kind]
            _check_connection(
                out, f"{pbase}.connection", params.get("connection"), wanted, connections
            )
            used_connections.add(str(params.get("connection")))
            extra = set(params) - {"connection"}
            if extra:
                out.add(pbase, "automation.parameters", f"不認得的參數：{_join(extra)}")
        elif kind == c.EXTERNAL_CALL_NODE:
            operation = _check_external(out, pbase, params, connections, dsl)
            if operation == "reportExport":
                if c.RECIPIENTS_NODE not in ancestors:
                    out.add(
                        path,
                        "automation.graph",
                        "匯出報表要接在收件人解析後面（平台以每位收件人自己的權限匯出）",
                    )
            else:
                has_action = True
                used_connections.add(str(params.get("connection")))
        elif kind == c.WAIT_NODE:
            _check_wait(out, pbase, params)
        elif kind == c.IF_NODE:
            if ancestors & {c.RECIPIENTS_NODE, c.EXTERNAL_CALL_NODE}:
                out.add(
                    path,
                    "automation.graph",
                    "IF 條件要放在收件人解析與外部呼叫之前（判斷的是觸發事件）",
                )
            _check_if(out, pbase, params, trigger, dsl)
        seen.setdefault(name, (kind, ancestors))
        previous = name
    if not has_action:
        out.add(
            f"{base}.nodes",
            "automation.graph",
            "流程沒有任何動作：至少要有送 Email、送 Teams 或呼叫外部連線其中一個節點",
        )
    for k, need in enumerate(flow.get("connections") or []):
        if str(need.get("key")) not in used_connections:
            out.add(
                f"{base}.connections[{k}]",
                "automation.connection",
                f"連線 {need.get('key')!r} 沒有被任何節點使用，請拿掉",
            )


def flow_issues(fragment: Mapping[str, Any], inputs: AutomationInputs) -> list[ValidationIssue]:
    """驗證 `AutomationFragment.model_dump()`（Pydantic 已驗過結構）；空清單＝合格。"""
    out = _Issues()
    dsl = DslIndex.of(inputs.dsl)
    keys: set[str] = set()
    names: set[str] = set()
    for i, flow in enumerate(fragment.get("flows") or []):
        base = f"$.flows[{i}]"
        key, name = str(flow.get("key")), str(flow.get("name"))
        if key in keys:
            out.add(f"{base}.key", "automation.duplicate", f"流程 key {key!r} 重複")
        if name in names:
            out.add(f"{base}.name", "automation.duplicate", f"流程名稱 {name!r} 重複")
        keys.add(key)
        names.add(name)
        if not _CODE.match(key):
            out.add(f"{base}.key", "automation.duplicate", "key 只能用小寫英文、數字與底線")
        _check_flow(out, base, flow, inputs, dsl)
    return sorted(out.items, key=lambda issue: issue.path)
