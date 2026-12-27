"""簽核引擎（#84）：transition、核准、退回、條件門檻、平行簽核、核准人解析、錯誤碼、簽核鏈。"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest

from tests.conftest import ClientFactory
from tests.runtime_approval_helpers import ApprovalWorld, approval_world, submit_transition
from tests.runtime_helpers import RuntimeDb, runtime_db

pytestmark = pytest.mark.integration

__all__ = ["runtime_db"]


@pytest.fixture
async def world(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory
) -> AsyncIterator[ApprovalWorld]:
    async with approval_world(runtime_db, redis_url, make_auth_client) as w:
        yield w


def ok(response: Any) -> Any:
    assert response.status_code == 200, response.text
    return response.json()["data"]


def error(response: Any, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    body: dict[str, Any] = response.json()["error"]
    assert body["code"] == code, body
    return body


def statuses(steps: list[dict[str, Any]]) -> list[tuple[str, uuid.UUID, str]]:
    return [(s["step_code"], s["approver_user_id"], s["status"]) for s in steps]


# ---- 完整劇本 ----


async def test_full_scenario_submit_approve_assign_start_close(world: ApprovalWorld) -> None:
    a1, pm, s1, s2 = (world.users[n] for n in ("a1", "pm", "s1", "s2"))
    record_id = await world.create("a1")

    # 1. 申請人送出 → 待主管核准；核准人是 P 的主管 pm
    result = ok(await world.transition("a1", record_id, "submit", {"comment": "請核准"}))
    assert result["record"]["values"]["state"] == "pending_manager"
    assert result["record"]["actions"] == []  # 簽核中不能直接修改或刪除
    [instance] = await world.instances(record_id)
    assert instance["status"] == "in_progress" and instance["transition"] == "submit"
    assert instance["from_state"] == "draft" and instance["target_state"] == "pending_assignment"
    assert instance["reject_to"] == "returned" and instance["requested_by"] == a1.id
    assert statuses(await world.steps(instance["id"])) == [("manager_approval", pm.id, "pending")]
    view = result["approvals"]
    assert view["state"]["code"] == "pending_manager"
    assert view["transitions"] == [] and view["approval_actions"] == []
    assert view["current_instance_id"] == str(instance["id"])
    [chain] = view["instances"]
    assert chain["current_step"] == "manager_approval"
    assert [s["status"] for s in chain["steps"]] == ["pending", "skipped"]
    assert chain["steps"][1]["skipped_reason"] == "condition"
    assert chain["steps"][0]["groups"][0]["approvers"][0]["user"]["name"] == pm.username

    # 主管的待簽有這張單、能核准退回；申請人沒有
    [item] = ok(await world.inbox("pm"))
    assert item["record_id"] == record_id and item["step"]["code"] == "manager_approval"
    assert item["requested_by"]["id"] == str(a1.id) and item["title"] == "新增報表"
    assert ok(await world.inbox("a1")) == []
    assert ok(await world.approvals("pm", record_id))["approval_actions"] == ["approve", "reject"]

    # 2. 主管核准 → 預估工時 12.5 ≤ 40，資訊部評估跳過 → 待指派
    result = ok(await world.decide("pm", record_id, "approve", "同意"))
    assert result["record"]["values"]["state"] == "pending_assignment"
    [instance] = await world.instances(record_id)
    assert instance["status"] == "approved" and instance["completed_at"] is not None
    [step] = await world.steps(instance["id"])
    assert step["status"] == "approved" and step["comment"] == "同意" and step["acted_at"]
    assert ok(await world.inbox("pm")) == []

    # 3. 資訊部指派（一併填 assignee）→ 4. 開始處理 → 更新進度 → 5. 結案
    assigned = ok(
        await world.transition("s1", record_id, "assign", {"values": {"assignee": str(s2.id)}})
    )
    assert assigned["record"]["values"]["state"] == "assigned"
    assert assigned["record"]["values"]["assignee"] == str(s2.id)
    assert assigned["record"]["display"]["assignee"] == s2.username
    ok(await world.transition("s1", record_id, "start"))
    ok(await world.transition("s1", record_id, "update_progress", {"values": {"progress": 60}}))
    closed = ok(
        await world.transition(
            "s1", record_id, "close", {"values": {"actual_hours": "10.5"}, "comment": "完成"}
        )
    )
    values = closed["record"]["values"]
    assert values["state"] == "closed" and values["progress"] == 100  # set_fields
    assert values["actual_hours"] == "10.5" and values["closed_at"] is not None
    assert closed["approvals"]["transitions"] == []  # 結案後沒有可做的動作

    history = await world.history(record_id)
    assert [(h["action"], h["from_state"], h["to_state"]) for h in history] == [
        ("create", None, "draft"),
        ("submit", "draft", "pending_manager"),
        ("approve", "pending_manager", "pending_assignment"),
        ("transition", "pending_assignment", "assigned"),
        ("transition", "assigned", "in_progress"),
        ("transition", "in_progress", "in_progress"),
        ("transition", "in_progress", "closed"),
    ]
    assert history[1]["comment"] == "請核准" and history[1]["transition"] == "submit"
    assert history[2]["step_code"] == "manager_approval" and history[2]["actor_id"] == pm.id
    assert history[3]["changes"] == {"assignee": {"from": None, "to": str(s2.id)}}
    assert history[5]["changes"] == {"progress": {"from": 0, "to": 60}}
    assert set(history[6]["changes"]) == {"actual_hours", "closed_at", "progress"}
    assert history[6]["comment"] == "完成" and history[6]["actor_id"] == s1.id

    # 應用事件（#68）：同一個交易寫進平台 event_outbox，依發生順序
    events = await world.outbox(record_id)
    assert [e["event_type"] for e in events] == [
        "record.created",
        "approval.submitted",
        "approval.approved",
        "approval.completed",
        "record.transitioned",
        "record.transitioned",
        "record.transitioned",
        "record.transitioned",
        "record.closed",
    ]
    assert {e["project_id"] for e in events} == {uuid.UUID(str(world.app.project["id"]))}
    assert {e["status"] for e in events} == {"pending"}
    assert [e["actor_user_id"] for e in events[:3]] == [a1.id, a1.id, pm.id]
    submitted = events[1]["payload"]
    assert submitted["application"]["code"] == world.app.code
    assert submitted["environment"] == "test"
    assert submitted["entity"]["code"] == "work_request"
    assert submitted["record_id"] == record_id and submitted["detail_page"] == "request_detail"
    assert submitted["applicant_id"] == str(a1.id)
    assert submitted["current_approver_ids"] == [str(pm.id)]
    assert submitted["title"] == "新增報表"
    assert submitted["from_state"]["code"] == "draft"
    assert submitted["to_state"] == {"code": "pending_manager", "name": "待主管核准"}
    assert submitted["step"]["code"] == "manager_approval"
    approved = events[2]["payload"]
    assert approved["step_completed"] is True and approved["current_approver_ids"] == []
    assert approved["applicant_id"] == str(a1.id)  # 申請人仍是送出的人，不是核准人
    # payload 不含姓名、email 等個資，也沒有 title 以外的欄位值
    for event in events:
        text = str(event["payload"])
        assert a1.username not in text and a1.email not in text and pm.email not in text
        assert "12.5" not in text  # estimated_hours

    # 明細的異動紀錄帶 transition 與 step 名稱
    entries = ok(await world.call("a1", "GET", f"{world.record(record_id)}/history"))
    assert entries[1]["transition"] == {"code": "submit", "name": "送出"}
    assert entries[2]["step"] == {"code": "manager_approval", "name": "主管核准"}
    assert entries[0]["transition"] is None and entries[0]["step"] is None


async def test_reject_and_resubmit_keeps_both_rounds(world: ApprovalWorld) -> None:
    record_id = await world.create("a1")
    ok(await world.transition("a1", record_id, "submit"))

    # 退回必填意見
    body = error(await world.decide("pm", record_id, "reject"), 422, "VALIDATION_ERROR")
    assert [(d["field"], d["code"]) for d in body["details"]] == [("comment", "required")]
    result = ok(await world.decide("pm", record_id, "reject", "請補上預算"))
    assert result["record"]["values"]["state"] == "returned"
    # 回應的 actions 是發動者（主管）的；申請人看到的是 returned（editable）可以修改
    assert ok(await world.call("a1", "GET", world.record(record_id)))["actions"] == ["update"]
    [first] = await world.instances(record_id)
    assert first["status"] == "rejected"

    # 申請人補件（returned 可以直接修改）再送出
    patched = await world.call("a1", "PATCH", world.record(record_id), {"title": "新增報表（補）"})
    assert patched.status_code == 200, patched.text
    ok(await world.transition("a1", record_id, "submit", {"comment": "已補上"}))
    ok(await world.decide("pm", record_id, "approve"))

    instances = await world.instances(record_id)
    assert [i["status"] for i in instances] == ["rejected", "approved"]
    assert [i["from_state"] for i in instances] == ["draft", "returned"]
    history = await world.history(record_id)
    assert [h["action"] for h in history] == [
        "create",
        "submit",
        "reject",
        "update",
        "submit",
        "approve",
    ]
    assert history[2]["comment"] == "請補上預算" and history[2]["to_state"] == "returned"
    chain = ok(await world.approvals("a1", record_id))["instances"]
    assert [c["status"] for c in chain] == ["approved", "rejected"]  # 新到舊
    assert chain[1]["steps"][0]["status"] == "rejected"
    assert chain[1]["steps"][0]["groups"][0]["approvers"][0]["comment"] == "請補上預算"
    events = [e["event_type"] for e in await world.outbox(record_id)]
    assert events == [
        "record.created",
        "approval.submitted",
        "approval.rejected",
        "approval.returned",
        "record.updated",
        "approval.submitted",
        "approval.approved",
        "approval.completed",
    ]
    rows = await world.outbox(record_id)
    assert rows[2]["payload"]["step_rejected"] is True
    assert rows[3]["payload"]["to_state"]["code"] == "returned"
    assert rows[4]["payload"]["changed_fields"] == ["title"]


# ---- 條件門檻 ----


async def test_threshold_adds_it_review_step(world: ApprovalWorld) -> None:
    s1, s2 = world.users["s1"], world.users["s2"]
    record_id = await world.create("a1", estimated_hours="50")
    ok(await world.transition("a1", record_id, "submit"))
    result = ok(await world.decide("pm", record_id, "approve"))

    assert result["record"]["values"]["state"] == "pending_it_review"
    [instance] = await world.instances(record_id)
    assert instance["status"] == "in_progress" and instance["current_step"] == 1
    rows = await world.steps(instance["id"])
    it_rows = {(r["approver_user_id"], r["status"]) for r in rows if r["seq"] == 1}
    assert it_rows == {(s1.id, "pending"), (s2.id, "pending")}
    assert [i["record_id"] for i in ok(await world.inbox("s1"))] == [record_id]
    events = await world.outbox(record_id)
    assert events[-1]["event_type"] == "approval.approved"
    assert events[-1]["payload"]["current_approver_ids"] == sorted([str(s1.id), str(s2.id)])

    # 同一群（it_staff）任一人簽核就代表整群；另一人的列變成 skipped，也不在他的待簽
    ok(await world.decide("s2", record_id, "approve"))
    assert await world.state(record_id) == "pending_assignment"
    after = {r["approver_user_id"]: r["status"] for r in await world.steps(instance["id"])}
    assert after[s2.id] == "approved" and after[s1.id] == "skipped"
    assert ok(await world.inbox("s1")) == []
    error(await world.decide("s1", record_id, "approve"), 409, "INVALID_TRANSITION")


async def test_threshold_below_skips_it_review(world: ApprovalWorld) -> None:
    record_id = await world.create("a1", estimated_hours="40")  # gt 40 才需要
    ok(await world.transition("a1", record_id, "submit"))
    [instance] = await world.instances(record_id)
    assert {r["seq"] for r in await world.steps(instance["id"])} == {0}
    ok(await world.decide("pm", record_id, "approve"))
    assert await world.state(record_id) == "pending_assignment"


# ---- 平行簽核 ----


def _parallel(mode: str) -> Any:
    def transform(dsl: dict[str, Any]) -> None:
        submit = submit_transition(dsl)
        submit["steps"] = [
            {
                "code": "joint_review",
                "name": "會簽",
                "state": "pending_it_review",
                "approvers": [
                    {"type": "role", "role": "it_staff"},
                    {"type": "role", "role": "manager"},
                ],
                "mode": mode,
            }
        ]

    return transform


@pytest.mark.parametrize("mode", ["all", "any"])
async def test_parallel_groups(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory, mode: str
) -> None:
    async with approval_world(
        runtime_db, redis_url, make_auth_client, dsl_transform=_parallel(mode)
    ) as w:
        record_id = await w.create("a1")
        ok(await w.transition("a1", record_id, "submit"))
        [instance] = await w.instances(record_id)
        groups = {
            (r["approver_group"], r["approver_user_id"]) for r in await w.steps(instance["id"])
        }
        assert groups == {
            (0, w.users["s1"].id),
            (0, w.users["s2"].id),
            (1, w.users["pm"].id),
            (1, w.users["tm"].id),
        }

        ok(await w.decide("s1", record_id, "approve"))
        if mode == "any":
            assert await w.state(record_id) == "pending_assignment"
            rows = {r["approver_user_id"]: r["status"] for r in await w.steps(instance["id"])}
            assert rows[w.users["pm"].id] == "skipped" and rows[w.users["tm"].id] == "skipped"
            return
        # all：資訊部這群同意了，還要主管群
        assert await w.state(record_id) == "pending_it_review"
        chain = ok(await w.approvals("a1", record_id))["instances"][0]
        assert [g["status"] for g in chain["steps"][0]["groups"]] == ["approved", "pending"]
        ok(await w.decide("tm", record_id, "approve"))
        assert await w.state(record_id) == "pending_assignment"


async def test_parallel_any_needs_every_group_to_reject(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory
) -> None:
    async with approval_world(
        runtime_db, redis_url, make_auth_client, dsl_transform=_parallel("any")
    ) as w:
        record_id = await w.create("a1")
        ok(await w.transition("a1", record_id, "submit"))
        ok(await w.decide("s1", record_id, "reject", "不同意"))
        assert await w.state(record_id) == "pending_it_review"  # 主管群還沒表示
        ok(await w.decide("pm", record_id, "reject", "也不同意"))
        assert await w.state(record_id) == "returned"


async def test_parallel_all_one_group_rejects(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory
) -> None:
    async with approval_world(
        runtime_db, redis_url, make_auth_client, dsl_transform=_parallel("all")
    ) as w:
        record_id = await w.create("a1")
        ok(await w.transition("a1", record_id, "submit"))
        ok(await w.decide("s1", record_id, "approve"))
        ok(await w.decide("pm", record_id, "reject", "預算不足"))
        assert await w.state(record_id) == "returned"
        [instance] = await w.instances(record_id)
        rows = {r["approver_user_id"]: r["status"] for r in await w.steps(instance["id"])}
        assert rows[w.users["pm"].id] == "rejected" and rows[w.users["tm"].id] == "skipped"


# ---- 停用的核准人 ----


@pytest.mark.parametrize("mode", ["all", "any"])
async def test_inactive_approver(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory, mode: str
) -> None:
    async with approval_world(
        runtime_db, redis_url, make_auth_client, dsl_transform=_parallel(mode)
    ) as w:
        record_id = await w.create("a1")
        ok(await w.transition("a1", record_id, "submit"))
        # 主管群（pm、tm）送出之後全部離職
        await w.deactivate("pm")
        await w.deactivate("tm")
        chain = ok(await w.approvals("a1", record_id))["instances"][0]
        managers = chain["steps"][0]["groups"][1]["approvers"]
        assert {a["user"]["active"] for a in managers} == {False}

        response = await w.decide("s1", record_id, "approve")
        if mode == "any":
            ok(response)
            assert await w.state(record_id) == "pending_assignment"
            return
        body = error(response, 409, "APPROVER_INACTIVE")
        assert w.users["pm"].username in body["message"]
        assert body["details"][0]["group"] == 1
        assert await w.state(record_id) == "pending_it_review"
        [instance] = await w.instances(record_id)
        assert {r["status"] for r in await w.steps(instance["id"])} == {"pending"}  # 沒有寫入
        # 仍然可以退回，讓申請人重新送出
        ok(await w.decide("s1", record_id, "reject", "核准人已離職，請重送"))
        assert await w.state(record_id) == "returned"


# ---- 核准人解析 ----


async def test_department_manager_walks_up_the_tree(world: ApprovalWorld) -> None:
    record_id = await world.create("a2")  # C 沒有主管 → P 的主管
    ok(await world.transition("a2", record_id, "submit"))
    [instance] = await world.instances(record_id)
    [step] = await world.steps(instance["id"])
    assert step["approver_user_id"] == world.users["pm"].id

    # P 的主管停用 → 往上到 T 的主管
    await world.deactivate("pm")
    other = await world.create("a1")
    ok(await world.transition("a1", other, "submit"))
    [instance] = await world.instances(other)
    [step] = await world.steps(instance["id"])
    assert step["approver_user_id"] == world.users["tm"].id


async def test_manager_submitting_goes_to_upper_manager(world: ApprovalWorld) -> None:
    record_id = await world.create("pm")
    ok(await world.transition("pm", record_id, "submit"))
    [instance] = await world.instances(record_id)
    [step] = await world.steps(instance["id"])
    assert step["approver_user_id"] == world.users["tm"].id


async def test_no_manager_anywhere_is_422(world: ApprovalWorld) -> None:
    record_id = await world.create("ax")
    body = error(await world.transition("ax", record_id, "submit"), 422, "APPROVER_UNRESOLVED")
    assert body["details"] == [
        {
            "step": "manager_approval",
            "group": 0,
            "type": "department_manager",
            "message": body["details"][0]["message"],
        }
    ]
    assert "主管" in body["message"]
    assert await world.state(record_id) == "draft"
    assert await world.instances(record_id) == []
    assert [h["action"] for h in await world.history(record_id)] == ["create"]
    assert [e["event_type"] for e in await world.outbox(record_id)] == ["record.created"]


async def test_record_user_field_empty_is_422(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory
) -> None:
    def transform(dsl: dict[str, Any]) -> None:
        submit_transition(dsl)["steps"][0]["approvers"] = [
            {"type": "record_user_field", "field": "assignee"}
        ]

    async with approval_world(
        runtime_db, redis_url, make_auth_client, dsl_transform=transform
    ) as w:
        empty = await w.create("a1")
        body = error(await w.transition("a1", empty, "submit"), 422, "APPROVER_UNRESOLVED")
        assert "處理人員" in body["message"]

        filled = await w.create("a1", assignee=str(w.users["s2"].id))
        ok(await w.transition("a1", filled, "submit"))
        [instance] = await w.instances(filled)
        [step] = await w.steps(instance["id"])
        assert step["approver_user_id"] == w.users["s2"].id and step["approver_type"] == (
            "record_user_field"
        )


async def test_org_change_after_submit_does_not_affect_pending(world: ApprovalWorld) -> None:
    record_id = await world.create("a1")
    ok(await world.transition("a1", record_id, "submit"))
    # 送出之後換主管：進行中的單仍由原來的 pm 簽
    await world.sql(
        "UPDATE departments SET manager_user_id = $1 WHERE id = $2",
        world.users["tm"].id,
        world.departments["P"],
    )
    # tm 不是這張單的核准人，也不在他的讀取範圍（T 部門）內 → 404
    error(await world.decide("tm", record_id, "approve"), 404, "NOT_FOUND")
    assert ok(await world.inbox("tm")) == []
    ok(await world.decide("pm", record_id, "approve"))


# ---- 錯誤碼 ----


async def test_transition_error_codes(world: ApprovalWorld) -> None:
    record_id = await world.create("a1")

    # 不存在的 transition、實體
    error(await world.transition("a1", record_id, "nothing"), 404, "NOT_FOUND")
    # 沒有角色：申請人不能指派
    error(await world.transition("a1", record_id, "assign"), 403, "FORBIDDEN")
    # 範圍外：別的申請人看不到這筆
    error(await world.transition("a2", record_id, "submit"), 404, "NOT_FOUND")
    error(await world.transition("a1", str(uuid.uuid4()), "submit"), 404, "NOT_FOUND")
    error(await world.transition("a1", "not-a-uuid", "submit"), 404, "NOT_FOUND")
    # 錯狀態：草稿不能開始處理
    body = error(await world.transition("s1", record_id, "start"), 409, "INVALID_TRANSITION")
    assert "草稿" in body["message"]

    ok(await world.transition("a1", record_id, "submit"))
    # 簽核中再送一次 → 409；簽核中不能直接修改或刪除
    error(await world.transition("a1", record_id, "submit"), 409, "INVALID_TRANSITION")
    error(
        await world.call("a1", "PATCH", world.record(record_id), {"title": "x"}),
        409,
        "RECORD_NOT_EDITABLE",
    )
    # 看得到這筆、但不是這一關的核准人 → 403；看不到又不是核准人 → 404
    error(await world.decide("s1", record_id, "approve"), 403, "FORBIDDEN")
    error(await world.decide("tm", record_id, "approve"), 404, "NOT_FOUND")
    # 核准時不能改欄位
    response = await world.call(
        "pm", "POST", f"{world.record(record_id)}/approval/approve", {"values": {"title": "x"}}
    )
    assert error(response, 422, "VALIDATION_ERROR")["details"][0]["code"] == "not_allowed"


async def test_no_active_approval_is_409(world: ApprovalWorld) -> None:
    record_id = await world.create("a1")
    body = error(await world.decide("pm", record_id, "approve"), 409, "INVALID_TRANSITION")
    assert "沒有進行中的簽核" in body["message"]


async def test_transition_values_only_declared_fields(world: ApprovalWorld) -> None:
    record_id = await world.create("a1")
    ok(await world.transition("a1", record_id, "submit"))
    ok(await world.decide("pm", record_id, "approve"))

    response = await world.transition(
        "s1",
        record_id,
        "assign",
        {"values": {"title": "改標題", "state": "closed", "nope": 1}},
    )
    details = {(d["field"], d["code"]) for d in error(response, 422, "VALIDATION_ERROR")["details"]}
    assert details == {
        ("title", "not_allowed"),
        ("state", "not_allowed"),
        ("nope", "unknown_field"),
        ("assignee", "required"),  # 指派必填處理人員
    }
    bad_type = await world.transition("s1", record_id, "assign", {"values": {"assignee": "x"}})
    assert ("assignee", "invalid_type") in {
        (d["field"], d["code"]) for d in error(bad_type, 422, "VALIDATION_ERROR")["details"]
    }
    inactive = world.users["a2"]
    await world.deactivate("a2")
    response = await world.transition(
        "s1", record_id, "assign", {"values": {"assignee": str(inactive.id)}}
    )
    assert error(response, 422, "VALIDATION_ERROR")["details"][0]["code"] == "user_inactive"
    assert await world.state(record_id) == "pending_assignment"


async def test_require_comment_and_bad_body(
    runtime_db: RuntimeDb, redis_url: str, make_auth_client: ClientFactory
) -> None:
    def transform(dsl: dict[str, Any]) -> None:
        submit_transition(dsl)["require_comment"] = True

    async with approval_world(
        runtime_db, redis_url, make_auth_client, dsl_transform=transform
    ) as w:
        record_id = await w.create("a1")
        body = error(
            await w.transition("a1", record_id, "submit", {"comment": "  "}),
            422,
            "VALIDATION_ERROR",
        )
        assert body["details"][0]["field"] == "comment"
        response = await w.call(
            "a1", "POST", f"{w.record(record_id)}/transitions/submit", ["not", "object"]
        )
        assert error(response, 422, "VALIDATION_ERROR")["details"][0]["field"] == "_record"
        ok(await w.transition("a1", record_id, "submit", {"comment": "請核准"}))


# ---- 簽核鏈與可用動作 ----


async def test_approvals_view_lists_only_my_available_transitions(world: ApprovalWorld) -> None:
    record_id = await world.create("a1")
    mine = ok(await world.approvals("a1", record_id))
    assert [t["code"] for t in mine["transitions"]] == ["submit"]
    assert mine["transitions"][0]["has_approval"] is True
    assert mine["state"] == {"code": "draft", "name": "草稿", "editable": True, "final": False}
    # 資訊部也有 applicant（default 角色），但 applicant 的範圍是 own：別人的單不能替他送出
    assert ok(await world.approvals("s1", record_id))["transitions"] == []

    ok(await world.transition("a1", record_id, "submit"))
    ok(await world.decide("pm", record_id, "approve"))
    staff = ok(await world.approvals("s1", record_id))
    assign = next(t for t in staff["transitions"] if t["code"] == "assign")
    assert assign["fields"] == [{"field": "assignee", "name": "處理人員", "required": True}]
    assert assign["to"]["code"] == "assigned" and assign["has_approval"] is False
    assert ok(await world.approvals("a1", record_id))["transitions"] == []


async def test_approver_outside_read_scope_can_view_and_act(world: ApprovalWorld) -> None:
    # tm（T 的主管，manager 角色的 department 範圍是 T）看不到 P 部門的單，
    # 但被指派簽核後可以看明細、簽核鏈並核准
    await world.deactivate("pm")
    record_id = await world.create("a1")
    ok(await world.transition("a1", record_id, "submit"))
    detail = await world.call("tm", "GET", world.record(record_id))
    assert detail.status_code == 200, detail.text
    history = await world.call("tm", "GET", f"{world.record(record_id)}/history")
    assert history.status_code == 200
    ok(await world.decide("tm", record_id, "approve"))
    # 別的 P 部門的單（他不是核准人）仍然看不到
    other = await world.create("a1")
    error(await world.call("tm", "GET", world.record(other)), 404, "NOT_FOUND")
