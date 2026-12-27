"""發布申請與兩段核准（P5-e2 #77；ADR-0008）：狀態機、權限、稽核、通知、事件、部署。

真 PostgreSQL／Redis＋runtime ASGI（`production_helpers.World`）；最後核准後的 worker 任務
（`jb_one.run_release`）以 Celery eager 在請求裡執行完，所以回應就是部署後的狀態。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest

from app.models import Notification
from jb_one_worker.production import ProductionHealthStep
from tests.production_helpers import API, PROD_KEY, TEST_KEY, World, world
from tests.release_helpers import ReleaseWorld, make_owner, make_release_world
from tests.runtime_helpers import runtime_db

pytestmark = pytest.mark.integration

__all__ = ["runtime_db", "world"]


@pytest.fixture(autouse=True)
def _fast_health_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ProductionHealthStep, "retry_interval_seconds", 0.0)


@pytest.fixture
async def rw(world: World) -> AsyncIterator[ReleaseWorld]:
    yield await make_release_world(world)


def _release_notes(notifications: list[Notification], release_id: str) -> list[str]:
    return [n.title for n in notifications if n.resource_id == release_id]


# ---- dsl_only：一般成員申請，Project owner 核准後部署 ----


async def test_member_request_is_approved_by_owner_and_deployed(rw: ReleaseWorld) -> None:
    v1 = await rw.tested_version()
    created = await rw.request(rw.member, v1, note="第一次上線")
    assert created.status_code == 201, created.text
    data = created.json()["data"]
    release_id = data["id"]
    assert data["status"] == "pending" and data["change_class"] == "dsl_only"
    assert data["base_version"] is None and data["version"]["version"] == 1
    assert data["current_stage"] == "owner" and data["required_stages"] == ["owner"]
    assert data["can_approve"] is False and data["can_cancel"] is True
    assert data["note"] == "第一次上線"
    snapshot = data["gate_snapshot"]
    assert {g["key"] for g in snapshot["gates"]} >= {"test_version", "scan", "qa", "secrets"}
    assert all(g["passed"] for g in snapshot["gates"])
    assert snapshot["schema_check"]["status"] == "planned"

    # 建立申請：通知 Project owner（不通知申請者）
    assert _release_notes(await rw.notifications(rw.owner), release_id)
    assert not _release_notes(await rw.notifications(rw.member), release_id)
    owner_view = (await rw.detail(rw.owner, release_id)).json()["data"]
    assert owner_view["can_approve"] is True and owner_view["can_cancel"] is False

    # 申請者不能核准自己的；IT Admin 不能核准 dsl_only 的 owner 階段
    assert (await rw.approve(rw.member, release_id)).status_code == 403
    assert (await rw.approve(rw.it_admin, release_id)).status_code == 403

    approved = await rw.approve(rw.owner, release_id, comment="OK")
    assert approved.status_code == 200, approved.text
    detail = approved.json()["data"]
    assert detail["status"] == "deployed", detail
    assert detail["deployment"]["environment"] == "production"
    assert detail["deployment"]["triggered_by"] == "release"
    assert detail["deployment"]["status"] == "succeeded"
    [approval] = detail["approvals"]
    assert approval["stage"] == "owner" and approval["auto"] is False
    assert approval["comment"] == "OK" and approval["approver"]["id"] == str(rw.owner.id)
    assert detail["decided_at"] is not None

    application, deployments = await rw.w.load()
    assert application.current_version_id == v1 and application.status == "published"
    production = [d for d in deployments if d.environment == "production"]
    assert [d.release_request_id for d in production] == [uuid.UUID(release_id)]

    # 稽核：每一筆都有誰、應用、版本、變更類型
    audits = await rw.release_audits(release_id)
    assert [a.action for a in audits] == [
        "release.requested",
        "release.approved",
        "release.deploying",
        "release.deployed",
    ]
    requested, approved_audit = audits[0], audits[1]
    assert requested.user_id == rw.member.id and requested.details["note"] == "第一次上線"
    assert approved_audit.user_id == rw.owner.id
    assert approved_audit.details["stage"] == "owner" and approved_audit.details["comment"] == "OK"
    for audit in audits:
        assert audit.details["application_id"] == str(rw.app_id)
        assert audit.details["app_version_id"] == str(v1) and audit.details["version"] == 1
        assert audit.details["change_class"] == "dsl_only"

    # 平台事件（outbox）與 SSE
    [requested_event] = await rw.outbox("release.requested")
    assert requested_event.actor_user_id == rw.member.id
    assert requested_event.payload["release"]["id"] == release_id
    assert "note" not in str(requested_event.payload)  # 申請說明不出平台
    [approved_event] = await rw.outbox("release.approved")
    assert approved_event.actor_user_id == rw.owner.id
    assert approved_event.payload["stage"] == "owner"
    [deployed_event] = await rw.outbox("release.deployed")
    assert deployed_event.payload["release"]["status"] == "deployed"
    for sse in ("release.requested", "release.approved", "release.deploying", "release.deployed"):
        [payload] = await rw.w.events(sse)
        assert payload["release_request_id"] == release_id

    # 核准、部署成功：通知申請者與 Project owner（不通知操作者自己的核准）
    member_notes = _release_notes(await rw.notifications(rw.member), release_id)
    assert len(member_notes) == 2  # 已核准、已部署
    assert all(n.category == "release" for n in await rw.notifications(rw.member))


async def test_owner_request_auto_approves_owner_stage_and_deploys(rw: ReleaseWorld) -> None:
    v1 = await rw.tested_version()
    data = await rw.publish(v1)
    release_id = data["id"]
    [approval] = await rw.approvals(release_id)
    assert approval.auto is True and approval.stage == "owner"
    assert approval.approver_id == rw.owner.id
    actions = [a.action for a in await rw.release_audits(release_id)]
    # 同一個交易寫入的兩筆（created_at 相同）不比順序
    assert set(actions[:2]) == {"release.requested", "release.owner_auto_approved"}
    assert actions[2:] == ["release.deploying", "release.deployed"]
    [auto_event] = await rw.outbox("release.approved")
    assert auto_event.payload["auto"] is True
    # 自動通過時不通知自己有新的申請；只有部署完成
    titles = _release_notes(await rw.notifications(rw.owner), release_id)
    assert len(titles) == 1 and "已部署" in titles[0]
    assert (await rw.w.load())[0].current_version_id == v1


# ---- code：兩段核准 ----


async def _code_world(rw: ReleaseWorld) -> None:
    await rw.w.set_secret(PROD_KEY, environment="production")
    await rw.w.set_secret(TEST_KEY, environment="test")


async def test_code_change_needs_owner_then_it_admin(rw: ReleaseWorld) -> None:
    await _code_world(rw)
    # 第一次發布、有程式碼服務 → code；owner 申請自動通過 owner 階段，等 IT Admin
    v1 = await rw.tested_version(service_seed="svc-1")
    first = (await rw.request(rw.owner, v1)).json()["data"]
    assert first["change_class"] == "code" and first["status"] == "owner_approved"
    assert first["required_stages"] == ["owner", "it_admin"]
    # 進入 IT Admin 階段：通知所有有 releases.approve.admin 的人
    for admin in (rw.it_admin, rw.it_admin2):
        assert _release_notes(await rw.notifications(admin), first["id"])
    assert not _release_notes(await rw.notifications(rw.member), first["id"])
    # 沒有 releases.approve.admin 的人（含 owner）不能核准 IT Admin 階段
    assert (await rw.approve(rw.owner, first["id"])).status_code == 403
    assert (await rw.approve(rw.member, first["id"])).status_code == 403
    done = await rw.approve(rw.it_admin, first["id"])
    assert done.status_code == 200 and done.json()["data"]["status"] == "deployed", done.text

    # 改程式碼服務 → code；一般成員申請
    v2 = await rw.tested_version(service_seed="svc-2")
    second = (await rw.request(rw.member, v2)).json()["data"]
    assert second["change_class"] == "code" and second["status"] == "pending"
    assert second["base_version"]["version"] == 1
    # 順序錯誤：owner 還沒核准就做 IT Admin 核准 → 409
    early = await rw.approve(rw.it_admin, second["id"])
    assert early.status_code == 409
    assert early.json()["error"]["code"] == "RELEASE_INVALID_TRANSITION"
    owner_ok = await rw.approve(rw.owner, second["id"])
    assert owner_ok.json()["data"]["status"] == "owner_approved"
    # owner 再按一次：已經不是 owner 階段（沒有權限碼）→ 403
    assert (await rw.approve(rw.owner, second["id"])).status_code == 403
    final = await rw.approve(rw.it_admin2, second["id"], comment="image 已確認")
    assert final.json()["data"]["status"] == "deployed", final.text
    stages = [(a.stage, a.approver_id) for a in await rw.approvals(second["id"])]
    assert stages == [("owner", rw.owner.id), ("it_admin", rw.it_admin2.id)]
    approved_events = await rw.outbox("release.approved")
    assert [e.payload["stage"] for e in approved_events][-2:] == ["owner", "it_admin"]
    assert (await rw.w.load())[0].current_version_id == v2


async def test_it_admin_stage_rejects_requester_and_owner_stage_approver(
    rw: ReleaseWorld,
) -> None:
    await _code_world(rw)
    # IT Admin 自己是 Project owner 並提出申請：owner 階段自動通過，一定要另一位 IT Admin 核准
    await make_owner(rw, rw.it_admin)
    v1 = await rw.tested_version(service_seed="a")
    mine = (await rw.request(rw.it_admin, v1)).json()["data"]
    assert mine["status"] == "owner_approved"
    [auto] = await rw.approvals(mine["id"])
    assert auto.auto is True and auto.approver_id == rw.it_admin.id
    denied = await rw.approve(rw.it_admin, mine["id"])
    assert denied.status_code == 403
    assert (await rw.approve(rw.it_admin2, mine["id"])).json()["data"]["status"] == "deployed"

    # owner 階段的核准者（同時是 IT Admin）不能再核准 IT Admin 階段
    await make_owner(rw, rw.it_admin2)
    v2 = await rw.tested_version(service_seed="b")
    theirs = (await rw.request(rw.member, v2)).json()["data"]
    assert (await rw.approve(rw.it_admin2, theirs["id"])).json()["data"]["status"] == (
        "owner_approved"
    )
    again = await rw.approve(rw.it_admin2, theirs["id"])
    assert again.status_code == 403
    assert "owner 階段的核准者" in again.json()["error"]["message"]
    assert (await rw.approve(rw.it_admin, theirs["id"])).json()["data"]["status"] == "deployed"


# ---- 權限：看不到 404、Auditor 唯讀 ----


async def test_visibility_and_read_only_roles(rw: ReleaseWorld) -> None:
    v1 = await rw.tested_version()
    release_id = (await rw.request(rw.member, v1)).json()["data"]["id"]
    # 非成員（看不到 Project）：申請、讀取、核准都是 404
    assert (await rw.request(rw.outsider, v1)).status_code == 404
    assert (await rw.detail(rw.outsider, release_id)).status_code == 404
    assert (await rw.approve(rw.outsider, release_id)).status_code == 404
    assert (await rw.reject(rw.outsider, release_id, "不行")).status_code == 404
    listed = await rw.outsider.get(f"{API}/releases")
    assert listed.status_code == 200 and listed.json()["data"] == []
    assert (await rw.detail(rw.owner, str(uuid.uuid4()))).status_code == 404
    # Auditor：applications.read 看得到全部，但不能核准或申請
    assert (await rw.detail(rw.auditor, release_id)).status_code == 200
    assert (await rw.approve(rw.auditor, release_id)).status_code == 403
    assert (await rw.request(rw.auditor, v1)).status_code == 403
    everything = await rw.auditor.get(f"{API}/releases", application_id=str(rw.app_id))
    assert [r["id"] for r in everything.json()["data"]] == [release_id]


# ---- 退回、取消、同時只有一筆 ----


async def test_reject_cancel_and_single_active_request(rw: ReleaseWorld) -> None:
    v1 = await rw.tested_version()
    first = (await rw.request(rw.member, v1)).json()["data"]
    # 同一個應用第二筆申請 → 409
    second = await rw.request(rw.owner, v1)
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "RELEASE_IN_PROGRESS"
    # 退回必填意見
    blank = await rw.reject(rw.owner, first["id"], "   ")
    assert blank.status_code == 422
    rejected = await rw.reject(rw.owner, first["id"], "測試報告不完整")
    assert rejected.status_code == 200 and rejected.json()["data"]["status"] == "rejected"
    [decision] = rejected.json()["data"]["approvals"]
    assert decision["decision"] == "rejected" and decision["comment"] == "測試報告不完整"
    # 退回後不能再核准、也不能取消
    late = await rw.approve(rw.owner, first["id"])
    assert late.status_code == 409
    assert late.json()["error"]["code"] == "RELEASE_INVALID_TRANSITION"
    assert (await rw.cancel(rw.member, first["id"])).status_code == 409
    [event] = await rw.outbox("release.rejected")
    assert event.actor_user_id == rw.owner.id
    assert "測試報告不完整" not in str(event.payload)  # 意見只進稽核與明細
    audit = [a for a in await rw.release_audits(first["id"]) if a.action == "release.rejected"]
    assert audit[0].details["comment"] == "測試報告不完整"
    assert _release_notes(await rw.notifications(rw.member), first["id"])

    # 取消只限申請者
    again = (await rw.request(rw.member, v1)).json()["data"]
    assert (await rw.cancel(rw.owner, again["id"])).status_code == 403
    cancelled = await rw.cancel(rw.member, again["id"])
    assert cancelled.status_code == 200 and cancelled.json()["data"]["status"] == "cancelled"
    assert (await rw.cancel(rw.member, again["id"])).status_code == 409
    assert "release.cancelled" in [a.action for a in await rw.release_audits(again["id"])]
    # 取消後可以重新申請
    assert (await rw.request(rw.member, v1)).status_code == 201


# ---- 變更類型 ----


async def test_change_classes(rw: ReleaseWorld) -> None:
    v1 = await rw.tested_version()
    await rw.publish(v1)

    def with_remark(field_type: str | None) -> dict[str, object]:
        dsl = rw.w_dsl()
        if field_type is not None:
            entity = next(e for e in dsl["entities"] if e["code"] == "work_request")
            entity["fields"].append({"code": "remark", "name": "備註", "type": field_type})
        return dsl

    # 純新增欄位 → dsl_only
    v2 = await rw.tested_version(dsl=with_remark("string"))
    plus = (await rw.request(rw.member, v2)).json()["data"]
    assert plus["change_class"] == "dsl_only"
    assert plus["gate_snapshot"]["schema_check"]["retained"] == []
    await rw.cancel(rw.member, plus["id"])
    await rw.publish(v2)

    # DSL 拿掉欄位 → destructive（正式環境保留不 DROP，要 IT Admin 核准）
    v3 = await rw.tested_version(dsl=with_remark(None))
    minus = (await rw.request(rw.member, v3)).json()["data"]
    assert minus["change_class"] == "destructive"
    assert minus["required_stages"] == ["owner", "it_admin"]
    retained = minus["gate_snapshot"]["schema_check"]["retained"]
    assert any(item["field"] == "remark" for item in retained)
    versions = (await rw.owner.get(f"{API}/applications/{rw.app_id}/versions")).json()["data"]
    assert {v["version"]: v["change_class"] for v in versions}[3] == "destructive"
    await rw.cancel(rw.member, minus["id"])

    # 型別不相容 → 申請被拒（正式環境會擋下）
    v4 = await rw.tested_version(dsl=with_remark("integer"))
    blocked = await rw.request(rw.member, v4)
    assert blocked.status_code == 409, blocked.text
    error = blocked.json()["error"]
    assert error["code"] == "RELEASE_SCHEMA_BLOCKED"
    assert any(d["field"] == "remark" for d in error["details"])
    assert await rw.w.load() and (await rw.w.load())[0].current_version_id == v2


async def test_first_release_with_code_services_is_code(rw: ReleaseWorld) -> None:
    await _code_world(rw)
    v1 = await rw.tested_version(service_seed="only")
    preview = await rw.member.get(f"{rw.releases_url}/preview", version_id=str(v1))
    data = preview.json()["data"]
    assert data["change_class"] == "code" and data["base_version"] is None
    assert data["required_stages"] == ["owner", "it_admin"]
    assert data["owner_auto_approved"] is False and data["can_request"] is True
    assert [s["status"] for s in data["services"]] == ["added"]
