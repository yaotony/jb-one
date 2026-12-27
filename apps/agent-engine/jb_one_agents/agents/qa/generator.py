"""平台依 Application DSL 自動產生的測試（P5-b1 #75；**不呼叫模型**）。

`generate_platform_cases(dsl)` 是純函式：同一份 DSL 一定產生相同的案例（含 fingerprint）。預期
結果一律依 DSL 的規格推導（`docs/APPLICATION_DSL.md` 的角色、權限、資料列範圍、欄位驗證、流程），
不是讀 runtime 的實作。案例類型：

- `api`：每個實體以權限最完整的角色做新增、列表、明細、修改、刪除（2xx 且資料一致；實體有簽核
  流程而初始狀態不可編輯時，修改與刪除預期 409）；必填沒填、格式不對預期 422（`details` 列出
  每個欄位的錯誤代碼）。
- `permission`：每個實體 × 每個角色的新增、讀取、修改、刪除（沒有該動作的權限預期 403、記錄不在
  讀取範圍預期 404）；每個有讀取權限的角色，同部門其他人、下層部門、上層部門、平行部門建立的
  記錄依 own／department／department_tree／all 看得到（200）或看不到（404）。
- `workflow`：每個 transition 由允許的角色執行成功、不允許的角色得到 403；有簽核步驟時，每一關
  落到正確的核准人（核准人看得到核准動作、其他人看不到）、核准後與退回後的狀態正確。

`generate_unit_cases(services)` 依版本的程式碼服務產生 `unit` 案例（引用最近一次通過的建置，
不重跑）；只改 DSL、沒有程式碼服務的版本沒有 `unit` 類型。

無法自動產生的案例（例如欄位 pattern 產生不出符合的值、流程條件無法預測）不會消失，會以
`expected.skip_reason` 標成 skipped，讓使用者知道哪些規則沒有被測到。
"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from jb_one_agents.agents.qa.conditions import SET, evaluate
from jb_one_agents.agents.qa.fixtures import (
    ACTIONS,
    ASSIGNEE_KEY,
    QaFixturePlan,
    plan_fixtures,
)
from jb_one_agents.agents.qa.model import TestCaseSpec, check, request_step
from jb_one_agents.agents.qa.values import (
    UnbuildableError,
    changed_value,
    comparable,
    dept_ref,
    invalid_value,
    user_ref,
    valid_value,
    var_ref,
)
from jb_one_dsl import ApplicationDsl
from jb_one_dsl.v1_0 import models as m

QA_COMMENT = "QA 自動測試"
LIST_PAGE_SIZE = 100
MAX_REFERENCE_DEPTH = 3
MAX_PATH_SEARCH = 200
_ACTION_LABELS = {"create": "新增", "read": "讀取", "update": "修改", "delete": "刪除"}
_SCOPE_LABELS = {
    "own": "own（自己建立的）",
    "department": "department（本部門）",
    "department_tree": "department_tree（本部門與下層）",
    "all": "all（全部）",
}
_UNKNOWN_FIELD = "qa_unknown_field"


def records_path(entity: str) -> str:
    return f"/entities/{entity}/records"


def record_path(entity: str, var: str, suffix: str = "") -> str:
    return f"/entities/{entity}/records/{{${var}}}{suffix}"


@dataclass
class _Created:
    """一筆建立記錄的步驟與它在產生測試時已知的欄位值。"""

    steps: list[dict[str, Any]]
    body: dict[str, Any]
    values: dict[str, Any]


@dataclass
class _Generator:
    dsl: ApplicationDsl
    plan: QaFixturePlan
    serial: int = 0
    cases: list[TestCaseSpec] = field(default_factory=list)

    # ---- 共用 ----

    def next_serial(self) -> int:
        self.serial += 1
        return self.serial

    def entity(self, code: str) -> m.Entity:
        return next(e for e in self.dsl.entities if e.code == code)

    def approval(self, code: str) -> m.Approval | None:
        return next((a for a in self.dsl.approvals if a.entity == code), None)

    def initially_editable(self, entity: str) -> bool:
        approval = self.approval(entity)
        if approval is None:
            return True
        return any(s.code == approval.initial_state and s.editable for s in approval.states)

    def managed_fields(self, entity: str) -> set[str]:
        """由 transition 填寫或自動寫入的欄位（建立記錄時不預先填，留給流程）。"""
        approval = self.approval(entity)
        if approval is None:
            return set()
        managed: set[str] = set()
        for transition in approval.transitions:
            managed.update(f.field for f in transition.fields)
            managed.update(f.field for f in transition.set_fields)
        return managed

    def skipped(self, type_: str, target: str, scenario: str, title: str, reason: str) -> None:
        self.cases.append(TestCaseSpec(type_, target, scenario, title, (), {"skip_reason": reason}))

    def first_role_with(self, entity: str, *actions: str) -> str | None:
        for role in self.dsl.roles:
            scopes = self.plan.user_scopes(entity, self.plan.role_user(role.code))
            if all(action in scopes for action in actions):
                return role.code
        return None

    # ---- 建立記錄 ----

    def create(
        self,
        entity_code: str,
        actor: str,
        var: str,
        *,
        with_references: bool = True,
        stack: tuple[str, ...] = (),
        status: int = 201,
        overrides: Mapping[str, Any] | None = None,
    ) -> _Created:
        """`actor` 建立一筆 `entity_code` 的步驟（必要時先建被參照的記錄）。"""
        if entity_code in stack or len(stack) > MAX_REFERENCE_DEPTH:
            raise UnbuildableError("參照的實體有循環或太深，無法自動準備參照資料")
        entity = self.entity(entity_code)
        managed = self.managed_fields(entity_code)
        serial = self.next_serial()
        actor_department = self.plan.users[actor].department
        unique_fields = {f for index in entity.indexes if index.unique for f in index.fields}
        steps: list[dict[str, Any]] = []
        body: dict[str, Any] = {}
        values: dict[str, Any] = {}
        for item in entity.fields:
            if overrides and item.code in overrides:
                body[item.code] = overrides[item.code]
                values[item.code] = overrides[item.code]
                continue
            if not item.required and item.code in managed:
                continue
            if isinstance(item, m.ReferenceField):
                if not with_references or not item.required:
                    continue
                scopes = self.plan.user_scopes(item.entity, actor)
                if "create" not in scopes or "read" not in scopes:
                    raise UnbuildableError(
                        f"「{self.plan.users[actor].name}」不能新增或讀取「{self.entity(item.entity).name}」，"
                        f"無法準備「{item.name}」參照的資料"
                    )
                ref_var = f"{var}_{item.code}"
                ref = self.create(item.entity, actor, ref_var, stack=(*stack, entity_code))
                steps += ref.steps
                body[item.code] = var_ref(ref_var)
                values[item.code] = var_ref(ref_var)
                continue
            try:
                value = valid_value(
                    item,
                    serial,
                    actor_department=actor_department,
                    user_value=ASSIGNEE_KEY,
                    unique=item.code in unique_fields,
                )
            except UnbuildableError:
                if item.required:
                    raise
                continue
            body[item.code] = value
            values[item.code] = value
        for item in entity.fields:
            if item.code in body or item.default is None:
                continue
            source = item.default
            values[item.code] = source.literal if isinstance(source, m.LiteralValue) else SET
        approval = self.approval(entity_code)
        checks = [check("data.values.created_by", "equals", user_ref(actor))]
        if approval is not None:
            values["state"] = approval.initial_state
            checks.append(check("data.values.state", "equals", approval.initial_state))
        values["created_by"] = SET
        values["created_department_id"] = SET
        for item in entity.fields:
            if item.code in body and comparable(item) and not isinstance(body[item.code], dict):
                checks.append(check(f"data.values.{item.code}", "equals", body[item.code]))
        steps.append(
            request_step(
                actor,
                "POST",
                records_path(entity_code),
                body=body,
                status=status,
                save={var: "data.id"} if status == 201 else None,
                checks=checks if status == 201 else None,
            )
        )
        return _Created(steps, body, values)

    def patch_body(self, entity_code: str, current: Mapping[str, Any]) -> dict[str, Any]:
        entity = self.entity(entity_code)
        managed = self.managed_fields(entity_code)
        serial = self.next_serial()
        for item in entity.fields:
            if item.code in managed:
                continue
            value = changed_value(item, current.get(item.code), serial)
            if value is not None:
                return {item.code: value}
        return {}

    # ---- api ----

    def api_cases(self, entity: m.Entity) -> None:
        target = entity.code
        title = f"{entity.name}：新增、列表、明細、修改、刪除"
        best: tuple[int, str] | None = None
        for index, role in enumerate(self.dsl.roles):
            scopes = self.plan.user_scopes(target, self.plan.role_user(role.code))
            if "create" not in scopes or "read" not in scopes:
                continue
            score = sum(action in scopes for action in ACTIONS) * 100 - index
            if best is None or score > best[0]:
                best = (score, role.code)
        if best is None:
            self.skipped("api", target, "crud", title, "沒有任何角色同時有新增與讀取權限")
            return
        role_code = best[1]
        actor = self.plan.role_user(role_code)
        scopes = self.plan.user_scopes(target, actor)
        title = f"{entity.name}：以「{self.plan.role_name(role_code)}」新增、列表、明細、修改、刪除"
        try:
            created = self.create(target, actor, "rec")
        except UnbuildableError as exc:
            self.skipped("api", target, "crud", title, str(exc))
        else:
            steps = list(created.steps)
            steps.append(
                request_step(
                    actor,
                    "GET",
                    f"{records_path(target)}?page_size={LIST_PAGE_SIZE}",
                    status=200,
                    checks=[check("data", "contains_id", var_ref("rec"))],
                )
            )
            steps.append(
                request_step(
                    actor,
                    "GET",
                    record_path(target, "rec"),
                    status=200,
                    checks=[check("data.id", "equals", var_ref("rec"))],
                )
            )
            editable = self.initially_editable(target)
            patch = self.patch_body(target, created.values)
            if patch:
                status = (
                    200 if "update" in scopes and editable else 409 if "update" in scopes else 403
                )
                steps.append(
                    request_step(
                        actor,
                        "PATCH",
                        record_path(target, "rec"),
                        body=patch,
                        status=status,
                        checks=[
                            check(f"data.values.{key}", "equals", value)
                            for key, value in patch.items()
                        ]
                        if status == 200
                        else None,
                    )
                )
            delete_status = (
                200 if "delete" in scopes and editable else 409 if "delete" in scopes else 403
            )
            steps.append(
                request_step(actor, "DELETE", record_path(target, "rec"), status=delete_status)
            )
            if delete_status == 200:
                steps.append(request_step(actor, "GET", record_path(target, "rec"), status=404))
            self.cases.append(
                TestCaseSpec(
                    "api",
                    target,
                    "crud",
                    title,
                    tuple(steps),
                    {"role": role_code, "initially_editable": editable},
                )
            )
        self.validation_cases(entity, actor)

    def validation_cases(self, entity: m.Entity, actor: str) -> None:
        target = entity.code
        required = [f.code for f in entity.fields if f.required and f.default is None]
        if required:
            self.cases.append(
                TestCaseSpec(
                    "api",
                    target,
                    "validation:required",
                    f"{entity.name}：必填欄位沒填時回 422",
                    (
                        request_step(
                            actor,
                            "POST",
                            records_path(target),
                            body={},
                            status=422,
                            checks=[
                                check(
                                    "error.details",
                                    "has_detail",
                                    {"field": code, "code": "required"},
                                )
                                for code in required
                            ],
                        ),
                    ),
                    {"required": required},
                )
            )
        title = f"{entity.name}：欄位格式不對時回 422"
        try:
            created = self.create(target, actor, "valid", with_references=False, status=422)
        except UnbuildableError as exc:
            self.skipped("api", target, "validation:format", title, str(exc))
            return
        body = dict(created.body)
        expected: list[dict[str, str]] = [{"field": _UNKNOWN_FIELD, "code": "unknown_field"}]
        body[_UNKNOWN_FIELD] = 1
        for item in entity.fields:
            invalid = invalid_value(item)
            if invalid is None:
                continue
            body[item.code] = invalid[0]
            expected.append({"field": item.code, "code": invalid[1]})
        self.cases.append(
            TestCaseSpec(
                "api",
                target,
                "validation:format",
                title,
                (
                    request_step(
                        actor,
                        "POST",
                        records_path(target),
                        body=body,
                        status=422,
                        checks=[
                            check("error.details", "has_detail", detail) for detail in expected
                        ],
                    ),
                ),
                {"details": expected},
            )
        )

    # ---- permission ----

    def creator_for(self, entity: str, *, exclude_role: str | None = None) -> str | None:
        """能建立這個實體的角色（依 DSL 順序；盡量不是 `exclude_role`）。"""
        candidates = [
            r.code
            for r in self.dsl.roles
            if "create" in self.plan.user_scopes(entity, self.plan.role_user(r.code))
        ]
        others = [c for c in candidates if c != exclude_role]
        chosen = others or candidates
        return chosen[0] if chosen else None

    def permission_cases(self, entity: m.Entity) -> None:
        target = entity.code
        editable = self.initially_editable(target)
        for role in self.dsl.roles:
            viewer = self.plan.role_user(role.code)
            scopes = self.plan.user_scopes(target, viewer)
            scenario = f"actions:{role.code}"
            title = f"{entity.name}：「{role.name}」的新增、讀取、修改、刪除權限"
            try:
                steps: list[dict[str, Any]] = []
                if "create" in scopes:
                    own = self.create(target, viewer, "own")
                    steps += own.steps
                    holder, record_var, values = viewer, "own", own.values
                else:
                    attempt = self.create(
                        target, viewer, "denied", with_references=False, status=403
                    )
                    steps += attempt.steps
                    creator_role = self.creator_for(target, exclude_role=role.code)
                    if creator_role is None:
                        holder = None
                        values = {}
                    else:
                        holder = self.plan.role_user(creator_role)
                        if holder == viewer:
                            holder = self.plan.role_user(creator_role, second=True)
                        record = self.create(target, holder, "target")
                        steps += record.steps
                        record_var, values = "target", record.values
                steps.append(
                    request_step(
                        viewer,
                        "GET",
                        f"{records_path(target)}?page_size={LIST_PAGE_SIZE}",
                        status=200 if "read" in scopes else 403,
                    )
                )
                if holder is not None:
                    readable = self.plan.allows(scopes.get("read"), holder, viewer)
                    read_status = 403 if "read" not in scopes else 200 if readable else 404
                    steps.append(
                        request_step(
                            viewer, "GET", record_path(target, record_var), status=read_status
                        )
                    )
                    for action, method in (("update", "PATCH"), ("delete", "DELETE")):
                        if "read" not in scopes:
                            status = 403
                        elif not readable:
                            status = 404
                        elif not self.plan.allows(scopes.get(action), holder, viewer):
                            status = 403
                        elif not editable:
                            status = 409
                        else:
                            status = 200
                        body = self.patch_body(target, values) if method == "PATCH" else None
                        steps.append(
                            request_step(
                                viewer,
                                method,
                                record_path(target, record_var),
                                body=body,
                                status=status,
                            )
                        )
            except UnbuildableError as exc:
                self.skipped("permission", target, scenario, title, str(exc))
                continue
            self.cases.append(
                TestCaseSpec(
                    "permission",
                    target,
                    scenario,
                    title,
                    tuple(steps),
                    {"role": role.code, "scopes": {k: sorted(v) for k, v in scopes.items()}},
                )
            )

    def scope_cases(self, entity: m.Entity) -> None:
        target = entity.code
        for role in self.dsl.roles:
            viewer = self.plan.role_user(role.code)
            scopes = self.plan.user_scopes(target, viewer)
            read = scopes.get("read")
            if not read:
                continue
            scope_text = "、".join(_SCOPE_LABELS[s] for s in sorted(read))
            title = f"{entity.name}：「{role.name}」的資料列範圍（{scope_text}）"
            scenario = f"scope:{role.code}"
            creator_role = self.creator_for(target, exclude_role=role.code)
            if creator_role is None:
                self.skipped("permission", target, scenario, title, "沒有任何角色可以新增這個實體")
                continue
            creators: list[tuple[str, str, str]] = []
            if "create" in scopes:
                creators.append(("own", viewer, "自己建立的"))
            same = self.plan.role_user(creator_role)
            if same == viewer:
                same = self.plan.role_user(creator_role, second=True)
            creators += [
                ("same_department", same, "同部門其他人建立的"),
                (
                    "child_department",
                    self.plan.role_user(creator_role, "sales_team"),
                    "下層部門建立的",
                ),
                ("parent_department", self.plan.role_user(creator_role, "hq"), "上層部門建立的"),
                (
                    "other_department",
                    self.plan.role_user(creator_role, "it"),
                    "平行的其他部門建立的",
                ),
            ]
            steps: list[dict[str, Any]] = []
            expected: dict[str, bool] = {}
            try:
                for var, creator, _ in creators:
                    steps += self.create(target, creator, var).steps
                for var, creator, label in creators:
                    visible = self.plan.allows(read, creator, viewer)
                    expected[var] = visible
                    steps.append(
                        request_step(
                            viewer,
                            "GET",
                            record_path(target, var),
                            status=200 if visible else 404,
                            note=f"{label}：{'看得到' if visible else '看不到'}",
                        )
                    )
            except UnbuildableError as exc:
                self.skipped("permission", target, scenario, title, str(exc))
                continue
            self.cases.append(
                TestCaseSpec(
                    "permission",
                    target,
                    scenario,
                    title,
                    tuple(steps),
                    {"role": role.code, "read_scopes": sorted(read), "visible": expected},
                )
            )

    # ---- workflow ----

    def workflow_cases(self, approval: m.Approval) -> None:
        target = approval.entity
        entity = self.entity(target)
        starters = {
            r for t in approval.transitions if approval.initial_state in t.from_ for r in t.roles
        }
        creator_role = next(
            (
                r.code
                for r in self.dsl.roles
                if r.code in starters
                and "create" in self.plan.user_scopes(target, self.plan.role_user(r.code))
            ),
            None,
        ) or self.creator_for(target)
        for transition in approval.transitions:
            base = f"transition:{transition.code}"
            title = f"{entity.name}：「{transition.name}」由允許的角色執行"
            if creator_role is None:
                self.skipped(
                    "workflow", target, f"{base}:allowed", title, "沒有任何角色可以新增這個實體"
                )
                continue
            creator = self.plan.role_user(creator_role)
            # 每個案例各自建立記錄、各自走到起始狀態（欄位值的序號不同，unique 欄位不會撞值）
            try:
                setup, values, state = self.path_to(approval, transition, creator)
            except UnbuildableError as exc:
                self.skipped("workflow", target, f"{base}:allowed", title, str(exc))
                continue
            self.allowed_case(approval, transition, creator, setup, values, state, title)
            self.conditional_steps_case(approval, transition, creator, values)
            setup, _, _ = self.path_to(approval, transition, creator)
            self.denied_case(approval, transition, creator, setup)
            if transition.steps:
                setup, values, state = self.path_to(approval, transition, creator)
                self.reject_case(approval, transition, creator, setup, values, state)

    def conditional_steps_case(
        self,
        approval: m.Approval,
        transition: m.Transition,
        creator: str,
        values: Mapping[str, Any],
    ) -> None:
        """有條件的簽核步驟在一般資料下被跳過時，另外用讓條件成立的資料測一次（每一關都要走到）。"""
        skipped = [
            step
            for step in transition.steps
            if step.condition is not None and evaluate(step.condition, values) is False
        ]
        if not skipped:
            return
        entity = self.entity(approval.entity)
        overrides: dict[str, Any] = {}
        for step in skipped:
            wanted = satisfy(step.condition, entity)
            if wanted is None:
                return
            overrides.update(wanted)
        names = "、".join(step.name for step in skipped)
        title = f"{entity.name}：「{transition.name}」條件成立時經過「{names}」"
        scenario = f"transition:{transition.code}:conditional_steps"
        try:
            setup, merged, state = self.path_to(approval, transition, creator, overrides)
            more, _ = self.move(approval, transition, creator, merged, check_routing=True)
        except UnbuildableError as exc:
            self.skipped("workflow", approval.entity, scenario, title, str(exc))
            return
        self.cases.append(
            TestCaseSpec(
                "workflow",
                approval.entity,
                scenario,
                title,
                tuple([*setup, *more]),
                {"from": state, "to": transition.to, "values": overrides},
            )
        )

    def transition_actor(self, transition: m.Transition, entity: str, creator: str) -> str | None:
        """允許的角色裡，記錄在「這些角色」的讀取範圍內的使用者（優先用建立者）。"""
        candidates = [creator]
        for role in transition.roles:
            if role in self.plan.role_index:
                candidates += [
                    self.plan.role_user(role),
                    self.plan.role_user(role, second=True),
                    self.plan.role_user(role, "hq"),
                ]
        for candidate in candidates:
            roles = self.plan.effective_roles(candidate) & set(transition.roles)
            if not roles:
                continue
            read = self.plan.scopes(entity, roles).get("read")
            if self.plan.allows(read, creator, candidate):
                return candidate
        return None

    def transition_body(
        self, transition: m.Transition, entity: m.Entity, actor: str
    ) -> dict[str, Any]:
        serial = self.next_serial()
        fields = {f.code: f for f in entity.fields}
        values: dict[str, Any] = {}
        for item in transition.fields:
            if not item.required:
                continue
            definition = fields[item.field]
            if isinstance(definition, m.ReferenceField):
                raise UnbuildableError(
                    f"「{transition.name}」需要填寫參照欄位「{definition.name}」，無法自動產生"
                )
            values[item.field] = valid_value(
                definition,
                serial,
                actor_department=self.plan.users[actor].department,
                user_value=ASSIGNEE_KEY,
            )
        body: dict[str, Any] = {"comment": QA_COMMENT}
        if values:
            body["values"] = values
        return body

    def apply_transition(
        self,
        transition: m.Transition,
        actor: str,
        values: Mapping[str, Any],
        body: Mapping[str, Any],
    ) -> dict[str, Any]:
        merged = dict(values)
        merged.update(body.get("values") or {})
        for item in transition.set_fields:
            source = item.source
            if isinstance(source, m.LiteralValue):
                merged[item.field] = source.literal
            elif source.from_ == "current_user":
                merged[item.field] = user_ref(actor)
            elif source.from_ == "current_user_department":
                merged[item.field] = dept_ref(self.plan.users[actor].department)
            else:
                merged[item.field] = SET
        return merged

    def applicable_steps(
        self, transition: m.Transition, merged: Mapping[str, Any]
    ) -> list[m.ApprovalStep]:
        result: list[m.ApprovalStep] = []
        for step in transition.steps:
            outcome = evaluate(step.condition, merged)
            if outcome is None:
                raise UnbuildableError(f"簽核步驟「{step.name}」的條件無法由平台預測")
            if outcome:
                result.append(step)
        return result

    def approver_users(
        self, step: m.ApprovalStep, merged: Mapping[str, Any], creator: str, requester: str
    ) -> list[str]:
        """每個核准群挑一位核准人（`any` 只取第一群）。"""
        groups: list[str] = []
        for approver in step.approvers:
            if isinstance(approver, m.RoleApprover):
                declared = next((r for r in self.dsl.roles if r.code == approver.role), None)
                if declared is not None and declared.default:
                    user = ASSIGNEE_KEY
                else:
                    user = self.plan.role_user(approver.role)
                    if user == requester:
                        user = self.plan.role_user(approver.role, second=True)
            elif isinstance(approver, m.DepartmentManagerApprover):
                field_code = approver.field or "created_department_id"
                if field_code == "created_department_id":
                    department = self.plan.users[creator].department
                else:
                    value = merged.get(field_code)
                    if not isinstance(value, str) or not value.startswith("$dept:"):
                        raise UnbuildableError(f"「{step.name}」的部門欄位沒有可預測的值")
                    department = value.removeprefix("$dept:")
                manager = self.plan.manager_of(department, requester)
                if manager is None:
                    raise UnbuildableError(f"「{step.name}」找不到部門主管")
                user = manager
            elif isinstance(approver, m.RecordUserFieldApprover):
                value = merged.get(approver.field)
                if not isinstance(value, str) or not value.startswith("$user:"):
                    raise UnbuildableError(f"「{step.name}」的核准人欄位沒有可預測的值")
                user = value.removeprefix("$user:")
            else:
                user = self.plan.employee_users[approver.employee_no]
            if user not in groups:
                groups.append(user)
        return groups[:1] if step.mode == "any" else groups

    def move(
        self,
        approval: m.Approval,
        transition: m.Transition,
        creator: str,
        values: Mapping[str, Any],
        *,
        check_routing: bool = False,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """執行 transition（含所有簽核步驟的核准）；回傳（步驟, 之後的已知欄位值）。"""
        entity = self.entity(approval.entity)
        actor = self.transition_actor(transition, approval.entity, creator)
        if actor is None:
            raise UnbuildableError(f"找不到可以執行「{transition.name}」而且看得到這筆記錄的使用者")
        condition = evaluate(transition.condition, values)
        if condition is not True:
            raise UnbuildableError(f"「{transition.name}」的前提條件無法由平台預測或不成立")
        body = self.transition_body(transition, entity, actor)
        merged = self.apply_transition(transition, actor, values, body)
        applicable = self.applicable_steps(transition, merged)
        path = record_path(approval.entity, "wf")
        first_state = applicable[0].state if applicable else transition.to
        steps = [
            request_step(
                actor,
                "POST",
                f"{path}/transitions/{transition.code}",
                body=body,
                status=200,
                checks=[check("data.record.values.state", "equals", first_state)],
                note=f"「{transition.name}」",
            )
        ]
        for index, step in enumerate(applicable):
            approvers = self.approver_users(step, merged, creator, actor)
            next_state = (
                applicable[index + 1].state if index + 1 < len(applicable) else transition.to
            )
            if check_routing:
                steps.append(
                    request_step(
                        approvers[0],
                        "GET",
                        f"{path}/approvals",
                        status=200,
                        checks=[check("data.approval_actions", "contains", "approve")],
                        note=f"「{step.name}」落到核准人",
                    )
                )
                creator_reads = self.plan.allows(
                    self.plan.user_scopes(approval.entity, creator).get("read"), creator, creator
                )
                if creator not in approvers and creator_reads:
                    steps.append(
                        request_step(
                            creator,
                            "GET",
                            f"{path}/approvals",
                            status=200,
                            checks=[check("data.approval_actions", "not_contains", "approve")],
                            note=f"「{step.name}」不是核准人的人沒有核准動作",
                        )
                    )
            for position, approver in enumerate(approvers):
                last = position == len(approvers) - 1
                steps.append(
                    request_step(
                        approver,
                        "POST",
                        f"{path}/approval/approve",
                        body={"comment": f"{QA_COMMENT}核准"},
                        status=200,
                        checks=[
                            check(
                                "data.record.values.state",
                                "equals",
                                next_state if last else step.state,
                            )
                        ],
                        note=f"「{step.name}」核准",
                    )
                )
        merged["state"] = transition.to
        return steps, merged

    def path_to(
        self,
        approval: m.Approval,
        transition: m.Transition,
        creator: str,
        overrides: Mapping[str, Any] | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, Any], str]:
        """建立記錄並走到 `transition` 的某個 from 狀態（BFS，同一個狀態只走第一條路）。"""
        created = self.create(approval.entity, creator, "wf", overrides=overrides)
        start = approval.initial_state
        queue: deque[tuple[str, list[dict[str, Any]], dict[str, Any]]] = deque(
            [(start, list(created.steps), dict(created.values))]
        )
        seen = {start}
        expansions = 0
        while queue:
            state, steps, values = queue.popleft()
            if state in transition.from_:
                return steps, values, state
            expansions += 1
            if expansions > MAX_PATH_SEARCH:
                break
            for candidate in approval.transitions:
                if state not in candidate.from_ or candidate.to in seen:
                    continue
                try:
                    more, merged = self.move(approval, candidate, creator, values)
                except UnbuildableError:
                    continue
                seen.add(candidate.to)
                queue.append((candidate.to, [*steps, *more], merged))
        names = "、".join(transition.from_)
        raise UnbuildableError(f"無法由初始狀態自動走到「{transition.name}」的起始狀態（{names}）")

    def allowed_case(
        self,
        approval: m.Approval,
        transition: m.Transition,
        creator: str,
        setup: list[dict[str, Any]],
        values: dict[str, Any],
        state: str,
        title: str,
    ) -> None:
        scenario = f"transition:{transition.code}:allowed"
        condition = evaluate(transition.condition, values)
        if condition is None:
            self.skipped(
                "workflow",
                approval.entity,
                scenario,
                title,
                f"「{transition.name}」的前提條件無法由平台預測",
            )
            return
        if condition is False:
            actor = self.transition_actor(transition, approval.entity, creator)
            if actor is None:
                self.skipped("workflow", approval.entity, scenario, title, "找不到允許執行的使用者")
                return
            entity = self.entity(approval.entity)
            steps = [
                *setup,
                request_step(
                    actor,
                    "POST",
                    record_path(approval.entity, "wf", f"/transitions/{transition.code}"),
                    body=self.transition_body(transition, entity, actor),
                    status=409,
                    note="前提條件不成立",
                ),
            ]
            self.cases.append(
                TestCaseSpec(
                    "workflow",
                    approval.entity,
                    scenario,
                    title,
                    tuple(steps),
                    {"from": state, "condition": False},
                )
            )
            return
        try:
            more, _ = self.move(approval, transition, creator, values, check_routing=True)
        except UnbuildableError as exc:
            self.skipped("workflow", approval.entity, scenario, title, str(exc))
            return
        self.cases.append(
            TestCaseSpec(
                "workflow",
                approval.entity,
                scenario,
                title,
                tuple([*setup, *more]),
                {"from": state, "to": transition.to, "steps": [s.code for s in transition.steps]},
            )
        )

    def denied_case(
        self,
        approval: m.Approval,
        transition: m.Transition,
        creator: str,
        setup: list[dict[str, Any]],
    ) -> None:
        scenario = f"transition:{transition.code}:denied"
        title_prefix = f"{self.entity(approval.entity).name}：「{transition.name}」"
        if self.plan.default_roles & set(transition.roles):
            return  # 預設角色可以執行＝所有人都可以，沒有「不允許的角色」
        best: tuple[int, str] | None = None
        for role in self.dsl.roles:
            if role.code in transition.roles or role.default:
                continue
            for candidate in (self.plan.role_user(role.code), self.plan.role_user(role.code, "hq")):
                read = self.plan.user_scopes(approval.entity, candidate).get("read")
                status = 403 if read is None or self.plan.allows(read, creator, candidate) else 404
                rank = 0 if status == 403 else 1
                if best is None or rank < best[0]:
                    best = (rank, candidate)
        if best is None:
            return
        user = best[1]
        read = self.plan.user_scopes(approval.entity, user).get("read")
        status = 403 if read is None or self.plan.allows(read, creator, user) else 404
        entity = self.entity(approval.entity)
        try:
            body = self.transition_body(transition, entity, user)
        except UnbuildableError as exc:
            self.skipped(
                "workflow", approval.entity, scenario, f"{title_prefix}不允許的角色", str(exc)
            )
            return
        name = self.plan.users[user].name
        steps = [
            *setup,
            request_step(
                user,
                "POST",
                record_path(approval.entity, "wf", f"/transitions/{transition.code}"),
                body=body,
                status=status,
                note=f"「{name}」不在允許的角色內",
            ),
        ]
        self.cases.append(
            TestCaseSpec(
                "workflow",
                approval.entity,
                scenario,
                f"{title_prefix}不允許的角色得到 {status}",
                tuple(steps),
                {"user": user, "status": status},
            )
        )

    def reject_case(
        self,
        approval: m.Approval,
        transition: m.Transition,
        creator: str,
        setup: list[dict[str, Any]],
        values: dict[str, Any],
        state: str,
    ) -> None:
        scenario = f"transition:{transition.code}:reject"
        entity_name = self.entity(approval.entity).name
        title = f"{entity_name}：「{transition.name}」退回後回到「{transition.reject_to}」"
        try:
            if evaluate(transition.condition, values) is not True:
                raise UnbuildableError(f"「{transition.name}」的前提條件無法由平台預測或不成立")
            actor = self.transition_actor(transition, approval.entity, creator)
            if actor is None:
                raise UnbuildableError("找不到允許執行的使用者")
            entity = self.entity(approval.entity)
            body = self.transition_body(transition, entity, actor)
            merged = self.apply_transition(transition, actor, values, body)
            applicable = self.applicable_steps(transition, merged)
            if not applicable or transition.reject_to is None:
                return
            approver = self.approver_users(applicable[0], merged, creator, actor)[0]
        except UnbuildableError as exc:
            self.skipped("workflow", approval.entity, scenario, title, str(exc))
            return
        path = record_path(approval.entity, "wf")
        steps = [
            *setup,
            request_step(
                actor,
                "POST",
                f"{path}/transitions/{transition.code}",
                body=body,
                status=200,
                checks=[check("data.record.values.state", "equals", applicable[0].state)],
            ),
            request_step(
                approver,
                "POST",
                f"{path}/approval/reject",
                body={"comment": f"{QA_COMMENT}退回"},
                status=200,
                checks=[check("data.record.values.state", "equals", transition.reject_to)],
                note=f"「{applicable[0].name}」退回",
            ),
        ]
        self.cases.append(
            TestCaseSpec(
                "workflow",
                approval.entity,
                scenario,
                title,
                tuple(steps),
                {"from": state, "reject_to": transition.reject_to},
            )
        )


def satisfy(condition: Any, entity: m.Entity) -> dict[str, Any] | None:
    """讓簡單的欄位條件成立的建立值（`eq`、`in`、`gt`、`gte`、`lt`、`lte` 與它們的 `and`）。

    欄位必須是這個實體的數字、enum、string 欄位，值也要在欄位的上下限內；做不到回 None。
    """
    if isinstance(condition, m.AndCondition):
        merged: dict[str, Any] = {}
        for part in condition.and_:
            wanted = satisfy(part, entity)
            if wanted is None:
                return None
            merged.update(wanted)
        return merged
    if not isinstance(condition, m.FieldCondition):
        return None
    definition = next((f for f in entity.fields if f.code == condition.field), None)
    if definition is None:
        return None
    target = condition.value
    if condition.op == "eq" and isinstance(target, str | int | float | bool):
        value: Any = target
    elif condition.op == "in" and isinstance(target, list) and target:
        value = target[0]
    elif condition.op in ("gt", "gte", "lt", "lte") and isinstance(target, int | float):
        if isinstance(target, bool):
            return None
        step = 1 if condition.op == "gt" else -1 if condition.op == "lt" else 0
        value = target + step
    else:
        return None
    if isinstance(definition, m.IntegerField | m.DecimalField):
        if isinstance(value, bool) or not isinstance(value, int | float):
            return None
        if definition.min is not None and value < definition.min:
            return None
        if definition.max is not None and value > definition.max:
            return None
        return {condition.field: int(value) if float(value).is_integer() else value}
    if isinstance(definition, m.EnumField):
        options = {o.value for o in definition.options}
        return {condition.field: value} if value in options else None
    if isinstance(definition, m.StringField | m.TextField) and isinstance(value, str):
        return {condition.field: value}
    return None


def generate_platform_cases(dsl: ApplicationDsl) -> list[TestCaseSpec]:
    """依 DSL 產生 api、permission、workflow 三類案例（純函式、結果穩定）。"""
    generator = _Generator(dsl=dsl, plan=plan_fixtures(dsl))
    for entity in dsl.entities:
        generator.api_cases(entity)
    for entity in dsl.entities:
        generator.permission_cases(entity)
        generator.scope_cases(entity)
    for approval in dsl.approvals:
        generator.workflow_cases(approval)
    return generator.cases


def generate_fixtures(dsl: ApplicationDsl) -> dict[str, Any]:
    """這份 DSL 的身分夾具（`jb_one_runtime.contracts.QaFixtures` 的 JSON 格式）。"""
    return plan_fixtures(dsl).fixtures_json()


UNIT_CHECKS: dict[str, str] = {"api": "pytest", "page": "vitest"}


def generate_unit_cases(services: Mapping[str, str]) -> list[TestCaseSpec]:
    """版本的程式碼服務（名稱 → kind）各一筆 `unit` 案例：引用最近一次通過的建置，不重跑。"""
    cases: list[TestCaseSpec] = []
    for name, kind in sorted(services.items()):
        check_name = UNIT_CHECKS.get(kind, "pytest")
        cases.append(
            TestCaseSpec(
                "unit",
                name,
                check_name,
                f"程式碼服務「{name}」的 {check_name}（引用最近一次通過的建置）",
                ({"kind": "build_check", "service": name, "check": check_name},),
                {"status": "passed"},
            )
        )
    return cases
