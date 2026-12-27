"""A08 自動化流程（P6-g2 #72）的範例：prompt 的範例與測試樣本共用。

對應 `jb_one_dsl.mvp_example()`（IT 工作需求管理系統：實體 `work_request`、角色 manager、報表
`requests_by_department`）。每次呼叫都回新的 dict，可以自由修改。
"""

from __future__ import annotations

from typing import Any

from jb_one_agents.agents.workflow.automation import catalog as c

SMTP = {"key": "mail", "type": "smtp", "purpose": "寄送通知信"}


def submitted_flow() -> dict[str, Any]:
    return {
        "key": "notify_manager_on_submit",
        "name": "送簽通知主管",
        "description": "需求單送出簽核時，寄 Email 通知目前這一關的核准人。",
        "trigger": {"event_type": "approval.submitted", "entity": "work_request"},
        "connections": [dict(SMTP)],
        "nodes": [
            {
                "name": "找出目前簽核人",
                "type": c.RECIPIENTS_NODE,
                "parameters": {"rules": [{"type": "current_approver"}], "channels": ["email"]},
            },
            {"name": "寄通知信", "type": c.SEND_EMAIL_NODE, "parameters": {"connection": "mail"}},
        ],
        "manual_inputs": [],
    }


def overdue_flow(*, remind_again_days: int | None = None) -> dict[str, Any]:
    """簽核逾期提醒；`remind_again_days` 有值時多一條分支：等幾天後再提醒一次（修改指令的範例）。"""
    nodes: list[dict[str, Any]] = [
        {
            "name": "找出目前簽核人",
            "type": c.RECIPIENTS_NODE,
            "parameters": {"rules": [{"type": "current_approver"}], "channels": ["email"]},
        },
        {"name": "寄逾期提醒", "type": c.SEND_EMAIL_NODE, "parameters": {"connection": "mail"}},
    ]
    if remind_again_days is not None:
        nodes += [
            {
                "name": f"等待 {remind_again_days} 天",
                "type": c.WAIT_NODE,
                "after": c.AFTER_TRIGGER,
                "parameters": {"amount": remind_again_days, "unit": "days"},
            },
            {
                "name": "再找一次目前簽核人",
                "type": c.RECIPIENTS_NODE,
                "parameters": {"rules": [{"type": "current_approver"}], "channels": ["email"]},
            },
            {"name": "再提醒一次", "type": c.SEND_EMAIL_NODE, "parameters": {"connection": "mail"}},
        ]
    description = "需求單在某一關等待超過逾期時間時，寄 Email 提醒目前的核准人。"
    if remind_again_days is not None:
        description += f"{remind_again_days} 天後若還沒簽，再提醒一次（那時已簽完就不會寄）。"
    return {
        "key": "approval_overdue_reminder",
        "name": "簽核逾期提醒",
        "description": description,
        "trigger": {"event_type": "approval.overdue", "entity": "work_request"},
        "connections": [dict(SMTP)],
        "nodes": nodes,
        "manual_inputs": [],
    }


def monthly_report_flow() -> dict[str, Any]:
    return {
        "key": "monthly_department_report",
        "name": "每月寄送部門需求統計",
        "description": "每月 1 日 08:00 把上個月的「各部門需求統計」（Excel）寄給主管；"
        "每位主管收到的是自己權限內的資料。",
        "trigger": {"event_type": c.SCHEDULE_TICK, "cron": "0 8 1 * *"},
        "connections": [dict(SMTP)],
        "nodes": [
            {
                "name": "找出主管",
                "type": c.RECIPIENTS_NODE,
                "parameters": {
                    "rules": [{"type": "app_role", "role": "manager"}],
                    "channels": ["email"],
                },
            },
            {
                "name": "匯出部門統計",
                "type": c.EXTERNAL_CALL_NODE,
                "parameters": {
                    "operation": "reportExport",
                    "report": "requests_by_department",
                    "format": "xlsx",
                    "range": "last_month",
                },
            },
            {"name": "寄報表", "type": c.SEND_EMAIL_NODE, "parameters": {"connection": "mail"}},
        ],
        "manual_inputs": [
            {"item": "確認主管（manager 角色）已在正式環境指派", "reason": "收件人依應用角色解析"}
        ],
    }


def approved_flow() -> dict[str, Any]:
    return {
        "key": "notify_applicant_on_approved",
        "name": "核准完成通知申請人",
        "description": "需求單的簽核全部通過時寄 Email 通知申請人，"
        "並送一則 Teams 訊息到資訊部頻道。",
        "trigger": {"event_type": "approval.completed", "entity": "work_request"},
        "connections": [
            dict(SMTP),
            {"key": "it_channel", "type": "teams_webhook", "purpose": "資訊部 Teams 頻道"},
        ],
        "nodes": [
            {
                "name": "找出申請人",
                "type": c.RECIPIENTS_NODE,
                "parameters": {"rules": [{"type": "applicant"}], "channels": ["email"]},
            },
            {"name": "寄核准通知", "type": c.SEND_EMAIL_NODE, "parameters": {"connection": "mail"}},
            {
                "name": "找出專案負責人",
                "type": c.RECIPIENTS_NODE,
                "after": c.AFTER_TRIGGER,
                "parameters": {
                    "rules": [{"type": "role", "role": "project:owner"}],
                    "channels": ["teams"],
                },
            },
            {
                "name": "送 Teams",
                "type": c.SEND_TEAMS_NODE,
                "parameters": {"connection": "it_channel"},
            },
        ],
        "manual_inputs": [],
    }


def sample_automation_fragment(*, remind_again_days: int | None = None) -> dict[str, Any]:
    """一份合格的 `submit_automation_flows` 輸入（對應 MVP 範例應用）。"""
    return {
        "summary": "產生 4 條自動化流程：送簽通知、逾期提醒、核准完成通知與每月報表寄送",
        "flows": [
            submitted_flow(),
            overdue_flow(remind_again_days=remind_again_days),
            approved_flow(),
            monthly_report_flow(),
        ],
    }
