"""通知版型（P6-c，#63）：平台產生 Email（主旨＋HTML＋純文字）與 Teams Adaptive Card。

版型在 `app/templates/notifications/`（Jinja2；HTML 自動跳脫），n8n 只負責呼叫，不在 n8n 裡寫 HTML。
內容：應用（Project）名稱、事件名稱、重點欄位、「開啟」連結
（`WEB_BASE_URL`，沒設定用 `FRONTEND_URL`）。

**只用 payload 裡已知的摘要欄位**（events.py 定義的 specification／task／error 代碼；發布事件的
release／application／version／deployment 摘要，P5-e2 #77；應用事件的應用、環境、資料類型、
單據標題、步驟與狀態名稱，P6-a2 #68）：
看不到 Project 的收件人拿到的 payload 只有 `project.name`，版型就只顯示事件名稱、不給專案連結。
渲染前會再依收件人可見性過濾一次（`render_for_recipient`），即使 n8n 送來完整 payload 也一樣。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import quote

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape
from markupsafe import escape

from app.schemas.notifications import RenderResult
from app.services.events import (
    AGENT_TASK_COMPLETED,
    AGENT_TASK_FAILED,
    APP_EVENT_TYPES,
    APPROVAL_OVERDUE,
    DEPLOYMENT_ROLLED_BACK,
    EVENT_LABELS,
    QA_COMPLETED,
    RELEASE_EVENT_TYPES,
    SCHEDULE_TICK,
    SPECIFICATION_CONFIRMED,
)

TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates" / "notifications"
_VALUE_MAX = 200
_STATUS_LABELS = {
    "confirmed": "已確認",
    "succeeded": "成功",
    "failed": "失敗",
    "draft": "草稿",
    "pending": "待 Project owner 核准",
    "owner_approved": "待 IT Admin 核准",
    "approved": "已核准",
    "deploying": "部署中",
    "deployed": "已部署",
    "rejected": "已退回",
    "cancelled": "已取消",
    "rolled_back": "已回復",
    "passed": "通過",
    "error": "執行錯誤",
}
_CHANGE_CLASS_LABELS = {"dsl_only": "只改 DSL", "code": "程式碼服務", "destructive": "破壞性變更"}
_STAGE_LABELS = {"owner": "Project owner", "it_admin": "IT Admin"}
_ENVIRONMENT_LABELS = {"test": "測試環境", "production": "正式環境"}
_ROLLBACK_TRIGGER_LABELS = {
    "auto_rollback": "部署當下自動回復",
    "maintenance": "觀察期自動回復",
    "user": "手動回復",
}


@lru_cache(maxsize=1)
def _environment() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(TEMPLATE_DIR)),
        autoescape=select_autoescape(enabled_extensions=("html.j2",), default_for_string=False),
        undefined=StrictUndefined,
        trim_blocks=False,
        keep_trailing_newline=False,
    )


@dataclass
class Highlight:
    label: str
    value: str


@dataclass
class NotificationContent:
    """渲染用的中間資料；Email、Teams、投遞告警共用。"""

    event_label: str
    headline: str
    project_name: str | None = None
    highlights: list[Highlight] = field(default_factory=list)
    link: str | None = None
    greeting: str | None = None
    limited: bool = False


def _short(value: Any) -> str:
    text = str(value)
    return text if len(text) <= _VALUE_MAX else text[: _VALUE_MAX - 1] + "…"


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def event_content(
    payload: dict[str, Any],
    *,
    link_base: str,
    greeting: str | None = None,
    limited: bool | None = None,
) -> NotificationContent:
    """把 envelope（已過濾）轉成版型資料。

    `limited` 沒指定時由 payload 判斷：`data` 只剩 `project` 就視為受限版本（看不到 Project）。
    """
    event_type = str(payload.get("event_type") or "")
    data = _dict(payload.get("data"))
    project = _dict(data.get("project"))
    project_name = project.get("name") if isinstance(project.get("name"), str) else None
    project_id = payload.get("project_id")
    label = EVENT_LABELS.get(event_type, event_type or "平台事件")
    if limited is None:
        limited = set(data.keys()) <= {"project"} and event_type in (
            SPECIFICATION_CONFIRMED,
            AGENT_TASK_COMPLETED,
            AGENT_TASK_FAILED,
            *RELEASE_EVENT_TYPES,
            QA_COMPLETED,
            *APP_EVENT_TYPES,
        )
    highlights: list[Highlight] = []
    link: str | None = f"{link_base}/projects/{project_id}" if project_id else None
    headline = f"{project_name}：{label}" if project_name else label

    spec = _dict(data.get("specification"))
    task = _dict(data.get("task"))
    if event_type == SPECIFICATION_CONFIRMED and spec:
        if spec.get("filename"):
            highlights.append(Highlight("文件", _short(spec["filename"])))
        if spec.get("version") is not None:
            highlights.append(Highlight("版本", f"v{spec['version']}"))
        if spec.get("status"):
            highlights.append(
                Highlight("狀態", _STATUS_LABELS.get(str(spec["status"]), _short(spec["status"])))
            )
        if project_id:
            link = f"{link_base}/projects/{project_id}/workspace"
    elif event_type in (AGENT_TASK_COMPLETED, AGENT_TASK_FAILED) and task:
        if task.get("name"):
            highlights.append(Highlight("任務", _short(task["name"])))
        if task.get("status"):
            highlights.append(
                Highlight("狀態", _STATUS_LABELS.get(str(task["status"]), _short(task["status"])))
            )
        error = _dict(data.get("error"))
        if error.get("code"):
            highlights.append(Highlight("錯誤代碼", _short(error["code"])))
        if project_id:
            link = f"{link_base}/projects/{project_id}/workspace"
    elif event_type in RELEASE_EVENT_TYPES:
        link = _release_highlights(event_type, data, highlights, link_base) or link
    elif event_type == QA_COMPLETED:
        link = _qa_highlights(data, highlights, link_base) or link
    elif event_type == SCHEDULE_TICK and not limited:
        # 排程（例如排程寄送報表，P6-e #66）：流程名稱與應觸發的時間
        if data.get("flow_name"):
            highlights.append(Highlight("流程", _short(data["flow_name"])))
        if data.get("scheduled_for"):
            highlights.append(Highlight("排程時間", _short(data["scheduled_for"])))
    elif event_type in APP_EVENT_TYPES and not limited:
        app_name, link = _app_highlights(event_type, data, highlights, link_base)
        if app_name:
            # 主旨與標題用應用名稱（一個 Project 一個應用，ADR-0003）；測試環境標示出來
            if data.get("environment") == "test":
                app_name = f"{app_name}（測試環境）"
            project_name = app_name
            headline = f"{app_name}：{label}"
    if payload.get("occurred_at"):
        highlights.append(Highlight("時間", _short(payload["occurred_at"])))
    if limited:
        link = link_base + "/"
    return NotificationContent(
        event_label=label,
        headline=headline,
        project_name=project_name,
        highlights=highlights,
        link=link,
        greeting=greeting,
        limited=limited,
    )


def _release_highlights(
    event_type: str, data: dict[str, Any], highlights: list[Highlight], link_base: str
) -> str | None:
    """發布事件（P5-e2 #77）的重點欄位；回傳「開啟」連結（申請明細或應用的發布分頁）。"""
    application = _dict(data.get("application"))
    if application.get("name"):
        highlights.append(Highlight("應用", _short(application["name"])))
    if event_type == DEPLOYMENT_ROLLED_BACK:
        deployment = _dict(data.get("deployment"))
        if data.get("to_version") is not None:
            origin = f"v{data['from_version']} → " if data.get("from_version") is not None else ""
            highlights.append(Highlight("版本", f"{origin}v{data['to_version']}"))
        trigger = str(deployment.get("triggered_by") or "")
        if trigger:
            highlights.append(Highlight("方式", _ROLLBACK_TRIGGER_LABELS.get(trigger, trigger)))
        if deployment.get("result"):
            result = str(deployment["result"])
            highlights.append(Highlight("結果", _STATUS_LABELS.get(result, _short(result))))
        app_id = application.get("id")
        return f"{link_base}/applications/{app_id}?tab=releases" if app_id else None
    release = _dict(data.get("release"))
    version = _dict(data.get("version"))
    if version.get("version") is not None:
        highlights.append(Highlight("版本", f"v{version['version']}"))
    change_class = str(release.get("change_class") or "")
    if change_class:
        highlights.append(
            Highlight("變更類型", _CHANGE_CLASS_LABELS.get(change_class, change_class))
        )
    stage = str(data.get("stage") or "")
    if stage:
        highlights.append(Highlight("核准階段", _STAGE_LABELS.get(stage, stage)))
    if release.get("status"):
        status = str(release["status"])
        highlights.append(Highlight("狀態", _STATUS_LABELS.get(status, _short(status))))
    if release.get("error_code"):
        highlights.append(Highlight("錯誤代碼", _short(release["error_code"])))
    release_id = release.get("id")
    return f"{link_base}/applications/releases/{release_id}" if release_id else None


def _qa_highlights(data: dict[str, Any], highlights: list[Highlight], link_base: str) -> str | None:
    """QA 事件（#152）的重點欄位；回傳 QA 執行明細的連結。"""
    application = _dict(data.get("application"))
    version = _dict(data.get("version"))
    run = _dict(data.get("qa_run"))
    if application.get("name"):
        highlights.append(Highlight("應用", _short(application["name"])))
    if version.get("version") is not None:
        highlights.append(Highlight("版本", f"v{version['version']}"))
    if run.get("status"):
        status = str(run["status"])
        highlights.append(Highlight("結果", _STATUS_LABELS.get(status, _short(status))))
    counts = [_dict(item) for item in _dict(data.get("by_type")).values()]
    if counts:
        total = sum(int(item.get("total") or 0) for item in counts)
        passed = sum(int(item.get("passed") or 0) for item in counts)
        highlights.append(Highlight("通過案例", f"{passed}／{total}"))
    app_id = application.get("id")
    run_id = run.get("id")
    if not app_id or not run_id:
        return None
    return f"{link_base}/applications/{app_id}?tab=tests&run={run_id}"


def _name(value: Any) -> str | None:
    """`{code, name}` 的名稱（沒有名稱用代碼）。"""
    item = _dict(value)
    text = item.get("name") or item.get("code")
    return _short(text) if text else None


def _app_highlights(
    event_type: str, data: dict[str, Any], highlights: list[Highlight], link_base: str
) -> tuple[str | None, str | None]:
    """應用事件（P6-a2 #68）的重點欄位；回傳（應用名稱, 開啟連結：單據明細頁或應用首頁）。"""
    application = _dict(data.get("application"))
    app_name = _name(application)
    environment = str(data.get("environment") or "")
    if app_name:
        highlights.append(Highlight("應用", app_name))
    if environment in _ENVIRONMENT_LABELS:
        highlights.append(Highlight("環境", _ENVIRONMENT_LABELS[environment]))
    if entity := _name(data.get("entity")):
        highlights.append(Highlight("資料類型", entity))
    if data.get("title") is not None:
        highlights.append(Highlight("單據", _short(data["title"])))
    if step := _name(data.get("step")):
        highlights.append(Highlight("簽核關卡", step))
    if state := _name(data.get("to_state")):
        highlights.append(Highlight("狀態", state))
    if event_type == APPROVAL_OVERDUE and data.get("pending_since"):
        highlights.append(Highlight("等待起始", _short(data["pending_since"])))
    code = application.get("code")
    if not isinstance(code, str) or not code:
        return app_name, None
    base = f"{link_base}/apps/{quote(code, safe='')}" + ("/test" if environment == "test" else "")
    page, record_id = data.get("detail_page"), data.get("record_id")
    if isinstance(page, str) and page and isinstance(record_id, str) and record_id:
        return app_name, f"{base}/{quote(page, safe='')}/{quote(record_id, safe='')}"
    return app_name, base


def _context(content: NotificationContent) -> dict[str, Any]:
    return {
        "event_label": content.event_label,
        "headline": content.headline,
        "project_name": content.project_name,
        "highlights": [{"label": h.label, "value": h.value} for h in content.highlights],
        "link": content.link,
        "greeting": content.greeting,
        "limited": content.limited,
    }


def render_email(content: NotificationContent) -> RenderResult:
    env = _environment()
    context = _context(content)
    subject = env.get_template("subject.txt.j2").render(context).strip()
    context["subject"] = subject
    return RenderResult(
        channel="email",
        subject=subject,
        html=env.get_template("email.html.j2").render(context),
        text=env.get_template("email.txt.j2").render(context).strip() + "\n",
    )


def render_teams(content: NotificationContent) -> RenderResult:
    env = _environment()
    context = _context(content)
    card: dict[str, Any] = json.loads(env.get_template("teams_card.json.j2").render(context))
    text = env.get_template("email.txt.j2").render(context).strip()
    return RenderResult(channel="teams", card=card, text=text)


def render(channel: str, content: NotificationContent) -> RenderResult:
    return render_email(content) if channel == "email" else render_teams(content)


# ---- 測試環境改寄的標示 ----


def redirect_notice(original: list[str]) -> str:
    return "【測試環境改寄】原收件人：" + ("、".join(original) if original else "（無）")


def with_redirect_notice_html(html: str, notice: str) -> str:
    banner = (
        '<div style="padding:12px 16px;margin:0 0 16px;background:#fff4d6;'
        'border:1px solid #e8c766;font-size:13px;">' + str(escape(notice)) + "</div>"
    )
    marker = "<body"
    index = html.find(marker)
    if index == -1:
        return banner + html
    close = html.find(">", index)
    return html[: close + 1] + banner + html[close + 1 :]


def with_redirect_notice_card(card: dict[str, Any], notice: str) -> dict[str, Any]:
    body = list(card.get("body") or [])
    body.insert(
        0, {"type": "TextBlock", "text": notice, "color": "Warning", "wrap": True, "size": "Small"}
    )
    return {**card, "body": body}
