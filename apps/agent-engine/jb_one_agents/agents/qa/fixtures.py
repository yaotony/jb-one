"""依 DSL 產生身分夾具，以及從 DSL 規格推導權限與資料列範圍（純函式，P5-b1 #75）。

部門（固定四個，含上下層與平行部門）：

    hq（總公司）
    ├── sales（業務部）
    │   └── sales_team（業務一課）
    └── it（資訊部）

使用者：
- 每個 DSL 角色在每個部門一位 `r<角色序號>_<部門>`（應用角色＝該角色），`sales` 另外多一位
  `r<序號>_sales_b`（測「同部門的其他使用者」）；
- 每個部門一位主管 `mgr_<部門>`（沒有應用角色，`departments.manager_user_id`）；
- `qa_assignee`（hq，沒有應用角色）：user 欄位的值；
- DSL 有 `user` 型別的核准人時，每個員工編號一位 `emp<序號>`（`employee_no` 就是那個編號）。

權限與範圍依 `docs/APPLICATION_DSL.md`「permissions」：使用者的有效角色＝指派的角色＋所有
`default` 角色；每個動作的範圍是有這個動作的角色的範圍聯集。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from jb_one_dsl import ApplicationDsl
from jb_one_dsl.v1_0 import models as m

ACTIONS: tuple[str, ...] = ("create", "read", "update", "delete")

DEPARTMENTS: tuple[tuple[str, str | None, str], ...] = (
    ("hq", None, "總公司"),
    ("sales", "hq", "業務部"),
    ("sales_team", "sales", "業務一課"),
    ("it", "hq", "資訊部"),
)
HOME_DEPARTMENT = "sales"
SECOND_USER_SUFFIX = "_b"
ASSIGNEE_KEY = "qa_assignee"


@dataclass(frozen=True)
class FixtureUser:
    key: str
    department: str
    roles: frozenset[str]
    name: str
    employee_no: str | None = None


@dataclass
class QaFixturePlan:
    dsl: ApplicationDsl
    users: dict[str, FixtureUser] = field(default_factory=dict)
    role_index: dict[str, int] = field(default_factory=dict)
    employee_users: dict[str, str] = field(default_factory=dict)

    # ---- 部門 ----

    @staticmethod
    def parent(department: str) -> str | None:
        return next((p for key, p, _ in DEPARTMENTS if key == department), None)

    @classmethod
    def subtree(cls, department: str) -> set[str]:
        result = {department}
        changed = True
        while changed:
            changed = False
            for key, parent, _ in DEPARTMENTS:
                if parent in result and key not in result:
                    result.add(key)
                    changed = True
        return result

    def manager_of(self, department: str, requester: str) -> str | None:
        """沿部門往上找第一位不是送出者的主管（夾具的主管都是啟用中）。"""
        current: str | None = department
        while current is not None:
            manager = f"mgr_{current}"
            if manager != requester:
                return manager
            current = self.parent(current)
        return None

    # ---- 角色與範圍 ----

    @property
    def default_roles(self) -> frozenset[str]:
        return frozenset(r.code for r in self.dsl.roles if r.default)

    def role_user(
        self, role: str, department: str = HOME_DEPARTMENT, *, second: bool = False
    ) -> str:
        suffix = SECOND_USER_SUFFIX if second else ""
        return f"r{self.role_index[role]}_{department}{suffix}"

    def effective_roles(self, user_key: str) -> frozenset[str]:
        return self.users[user_key].roles | self.default_roles

    def scopes(self, entity: str, roles: Iterable[str]) -> dict[str, frozenset[str]]:
        wanted = set(roles)
        result: dict[str, set[str]] = {}
        for permission in self.dsl.permissions:
            if permission.entity != entity or permission.role not in wanted:
                continue
            for action in permission.actions:
                result.setdefault(action, set()).add(permission.scope)
        return {action: frozenset(scopes) for action, scopes in result.items()}

    def user_scopes(self, entity: str, user_key: str) -> dict[str, frozenset[str]]:
        return self.scopes(entity, self.effective_roles(user_key))

    def allows(self, scopes: frozenset[str] | None, creator: str, viewer: str) -> bool:
        """`viewer` 依 `scopes` 能不能碰 `creator` 建立的記錄（建立當下的部門＝夾具的部門）。"""
        if not scopes:
            return False
        if "all" in scopes:
            return True
        created_department = self.users[creator].department
        viewer_department = self.users[viewer].department
        if "own" in scopes and creator == viewer:
            return True
        if "department" in scopes and created_department == viewer_department:
            return True
        return "department_tree" in scopes and created_department in self.subtree(viewer_department)

    def role_name(self, role: str) -> str:
        return next((r.name for r in self.dsl.roles if r.code == role), role)

    # ---- 夾具 JSON（`jb_one_runtime.contracts.QaFixtures` 的格式） ----

    def fixtures_json(self) -> dict[str, Any]:
        return {
            "departments": [
                {
                    "key": key,
                    "parent_key": parent,
                    "manager_user_key": f"mgr_{key}",
                    "name": name,
                }
                for key, parent, name in DEPARTMENTS
            ],
            "users": [
                {
                    "key": user.key,
                    "department_key": user.department,
                    "app_roles": sorted(user.roles),
                    "name": user.name,
                    **({"employee_no": user.employee_no} if user.employee_no else {}),
                }
                for user in self.users.values()
            ],
        }


def _user_approver_numbers(dsl: ApplicationDsl) -> list[str]:
    numbers: list[str] = []
    for approval in dsl.approvals:
        for transition in approval.transitions:
            for step in transition.steps:
                for approver in step.approvers:
                    if isinstance(approver, m.UserApprover) and approver.employee_no not in numbers:
                        numbers.append(approver.employee_no)
    return numbers


def plan_fixtures(dsl: ApplicationDsl) -> QaFixturePlan:
    """依 DSL 的角色產生身分夾具（同一份 DSL 一定產生相同的夾具）。"""
    plan = QaFixturePlan(dsl=dsl)
    department_names = {key: name for key, _, name in DEPARTMENTS}
    for index, role in enumerate(dsl.roles):
        plan.role_index[role.code] = index
        for department, _, _ in DEPARTMENTS:
            key = f"r{index}_{department}"
            plan.users[key] = FixtureUser(
                key,
                department,
                frozenset({role.code}),
                f"{role.name}（{department_names[department]}）",
            )
        second = f"r{index}_{HOME_DEPARTMENT}{SECOND_USER_SUFFIX}"
        plan.users[second] = FixtureUser(
            second,
            HOME_DEPARTMENT,
            frozenset({role.code}),
            f"{role.name}（{department_names[HOME_DEPARTMENT]}）二",
        )
    for department, _, name in DEPARTMENTS:
        key = f"mgr_{department}"
        plan.users[key] = FixtureUser(key, department, frozenset(), f"{name}主管")
    plan.users[ASSIGNEE_KEY] = FixtureUser(ASSIGNEE_KEY, "hq", frozenset(), "QA 指定人員")
    for index, number in enumerate(_user_approver_numbers(dsl)):
        key = f"emp{index}"
        plan.users[key] = FixtureUser(key, "hq", frozenset(), f"員工 {number}", employee_no=number)
        plan.employee_users[number] = key
    return plan
