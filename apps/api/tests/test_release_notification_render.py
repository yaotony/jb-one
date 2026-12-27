"""發布事件的通知版型（P5-e2 #77）：Email／Teams 的重點欄位與「開啟」連結；
六個事件都出現在通知偏好與自動化流程的觸發型別。"""

from __future__ import annotations

import uuid

from app.services.events import EVENT_LABELS, EVENT_TYPES, RELEASE_EVENT_TYPES
from app.services.notification_preferences import NOTIFIABLE_EVENT_TYPES
from app.services.notification_render import event_content, render_email, render_teams

LINK = "https://jb-one.example"
APP_ID = uuid.uuid4()
RELEASE_ID = uuid.uuid4()
PROJECT_ID = uuid.uuid4()


def _release_payload(event_type: str, **data: object) -> dict[str, object]:
    return {
        "schema_version": 1,
        "event_id": str(uuid.uuid4()),
        "event_type": event_type,
        "occurred_at": "2026-12-28T09:00:00+08:00",
        "project_id": str(PROJECT_ID),
        "actor_user_id": None,
        "data": {
            "release": {
                "id": str(RELEASE_ID),
                "status": "owner_approved",
                "change_class": "code",
                "requested_by": str(uuid.uuid4()),
                "error_code": None,
            },
            "application": {"id": str(APP_ID), "code": "leave", "name": "請假系統"},
            "version": {"id": str(uuid.uuid4()), "version": 7},
            "base_version": {"id": str(uuid.uuid4()), "version": 6},
            "project": {"id": str(PROJECT_ID), "name": "請假專案"},
            **data,
        },
    }


def test_release_events_are_registered_with_labels() -> None:
    assert RELEASE_EVENT_TYPES == (
        "release.requested",
        "release.approved",
        "release.rejected",
        "release.deployed",
        "release.failed",
        "deployment.rolled_back",
    )
    for code in RELEASE_EVENT_TYPES:
        assert code in EVENT_TYPES and code in NOTIFIABLE_EVENT_TYPES
        assert EVENT_LABELS[code]


def test_release_approved_renders_highlights_and_release_link() -> None:
    content = event_content(_release_payload("release.approved", stage="owner"), link_base=LINK)
    values = {h.label: h.value for h in content.highlights}
    assert values["應用"] == "請假系統" and values["版本"] == "v7"
    assert values["變更類型"] == "程式碼服務" and values["核准階段"] == "Project owner"
    assert values["狀態"] == "待 IT Admin 核准"
    assert content.link == f"{LINK}/applications/releases/{RELEASE_ID}"
    email = render_email(content)
    assert email.subject is not None and "發布核准" in email.subject
    assert f"/applications/releases/{RELEASE_ID}" in (email.text or "")
    teams = render_teams(content)
    assert teams.card is not None


def test_rollback_event_links_to_application_releases_tab() -> None:
    payload = _release_payload(
        "deployment.rolled_back",
        deployment={
            "id": str(uuid.uuid4()),
            "triggered_by": "auto_rollback",
            "result": "succeeded",
        },
        from_version=7,
        to_version=6,
    )
    content = event_content(payload, link_base=LINK)
    values = {h.label: h.value for h in content.highlights}
    assert values["版本"] == "v7 → v6" and values["方式"] == "部署當下自動回復"
    assert content.link == f"{LINK}/applications/{APP_ID}?tab=releases"


def test_limited_payload_shows_only_the_event_name() -> None:
    payload = _release_payload("release.failed")
    payload["data"] = {"project": {"name": "請假專案"}}
    content = event_content(payload, link_base=LINK)
    assert content.limited is True and content.link == LINK + "/"
    assert [h.label for h in content.highlights] == ["時間"]
