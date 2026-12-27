"""應用事件的通知版型（P6-a2 #68）：重點欄位、「開啟」連結（單據明細頁，測試／正式環境的路徑不同）、
主旨標示測試環境、看不到 Project 的人只拿到受限內容；型別與 runtime 一致。"""

from __future__ import annotations

import uuid
from typing import Any

from app.services.events import APP_EVENT_TYPES, EVENT_LABELS, EVENT_TYPES
from app.services.notification_preferences import NOTIFIABLE_EVENT_TYPES
from app.services.notification_render import event_content, render_email
from jb_one_runtime import app_events

LINK = "https://jb-one.example"
RECORD_ID = str(uuid.uuid4())


def _payload(event_type: str, environment: str = "test", **data: Any) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "event_id": str(uuid.uuid4()),
        "event_type": event_type,
        "occurred_at": "2026-12-27T09:00:00+08:00",
        "project_id": str(uuid.uuid4()),
        "actor_user_id": None,
        "data": {
            "application": {"id": str(uuid.uuid4()), "code": "travel", "name": "差旅系統"},
            "environment": environment,
            "entity": {"code": "trip", "name": "差旅申請"},
            "record_id": RECORD_ID,
            "title": "台中拜訪客戶",
            "detail_page": "trip_detail",
            "applicant_id": str(uuid.uuid4()),
            "current_approver_ids": [],
            "transition": {"code": "submit", "name": "送出"},
            "from_state": {"code": "draft", "name": "草稿"},
            "to_state": {"code": "pending_manager", "name": "待主管核准"},
            "instance_id": str(uuid.uuid4()),
            "step": {"code": "manager", "name": "主管核准"},
            **data,
        },
    }


def test_app_event_types_match_runtime() -> None:
    assert set(APP_EVENT_TYPES) == set(app_events.EVENT_TYPES)
    for code in APP_EVENT_TYPES:
        assert code in EVENT_TYPES and code in NOTIFIABLE_EVENT_TYPES and EVENT_LABELS[code]


def test_submitted_email_links_to_record_in_test_environment() -> None:
    content = event_content(_payload("approval.submitted"), link_base=LINK)
    assert content.project_name == "差旅系統（測試環境）"
    assert content.link == f"{LINK}/apps/travel/test/trip_detail/{RECORD_ID}"
    highlights = {h.label: h.value for h in content.highlights}
    assert highlights["應用"] == "差旅系統" and highlights["環境"] == "測試環境"
    assert highlights["資料類型"] == "差旅申請" and highlights["單據"] == "台中拜訪客戶"
    assert highlights["簽核關卡"] == "主管核准" and highlights["狀態"] == "待主管核准"
    email = render_email(content)
    assert email.subject == "[jb-one] 差旅系統（測試環境）｜送出簽核"
    assert email.html is not None and "台中拜訪客戶" in email.html


def test_production_link_and_overdue_highlight() -> None:
    payload = _payload("approval.overdue", "production", pending_since="2026-12-26T09:00:00+00:00")
    content = event_content(payload, link_base=LINK)
    assert content.project_name == "差旅系統"
    assert content.link == f"{LINK}/apps/travel/trip_detail/{RECORD_ID}"
    assert {h.label: h.value for h in content.highlights}["等待起始"].startswith("2026-12-26")


def test_without_detail_page_links_to_app_home() -> None:
    content = event_content(_payload("record.created", detail_page=None), link_base=LINK)
    assert content.link == f"{LINK}/apps/travel/test"


def test_limited_payload_hides_record() -> None:
    payload = _payload("approval.completed")
    payload["data"] = {"project": {"name": "差旅專案"}}
    content = event_content(payload, link_base=LINK)
    assert content.limited is True
    assert content.link == f"{LINK}/"
    assert all(h.label not in ("單據", "應用") for h in content.highlights)
