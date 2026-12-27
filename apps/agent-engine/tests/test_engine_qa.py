"""A09 QA（P5-b1 #75）：平台依 DSL 產生測試（純函式、穩定）、執行器、testing 階段流程。"""

from __future__ import annotations

import copy
import json
import uuid
from dataclasses import dataclass, field
from typing import Any, cast

import pytest

from jb_one_agents.agents import AgentError, agent_for_stage
from jb_one_agents.agents.qa import (
    QaRunOutcome,
    TestCaseSpec,
    generate_fixtures,
    generate_platform_cases,
    generate_unit_cases,
    run_case,
    run_testing_stage,
)
from jb_one_agents.agents.qa.executor import ResultStatus
from jb_one_agents.agents.qa.fixtures import plan_fixtures
from jb_one_agents.agents.qa.values import UnbuildableError, sample_for_pattern, unique_variant
from jb_one_agents.orchestrator import DEFERRED_STAGES, STAGES, plan_generation
from jb_one_agents.tools import AGENT_TOOLS
from jb_one_dsl import ApplicationDsl, load_dsl, mvp_example


def _mvp() -> ApplicationDsl:
    return load_dsl(mvp_example())


def _four_scopes() -> ApplicationDsl:
    """MVP 加上 department_tree 與 all，四種資料列範圍都有。"""
    raw = mvp_example()
    raw["roles"].append({"code": "director", "name": "處長"})
    raw["permissions"] = [
        {
            "role": "applicant",
            "entity": "work_request",
            "actions": ["create", "read", "update"],
            "scope": "own",
        },
        {"role": "manager", "entity": "work_request", "actions": ["read"], "scope": "department"},
        {
            "role": "director",
            "entity": "work_request",
            "actions": ["read"],
            "scope": "department_tree",
        },
        {
            "role": "it_staff",
            "entity": "work_request",
            "actions": ["read", "delete"],
            "scope": "all",
        },
    ]
    return load_dsl(raw)


def _case(cases: list[TestCaseSpec], scenario: str) -> TestCaseSpec:
    return next(c for c in cases if c.scenario == scenario)


def test_generation_is_pure_and_stable() -> None:
    first = generate_platform_cases(_mvp())
    second = generate_platform_cases(_mvp())
    assert [c.to_json() for c in first] == [c.to_json() for c in second]
    fingerprints = [c.fingerprint for c in first]
    assert len(set(fingerprints)) == len(fingerprints)
    assert all(len(f) == 64 for f in fingerprints)
    assert {c.type for c in first} == {"api", "permission", "workflow"}
    # 同一份 DSL 產生同一份夾具；JSON 可序列化
    assert generate_fixtures(_mvp()) == generate_fixtures(_mvp())
    json.dumps([c.to_json() for c in first], ensure_ascii=False)
    assert [TestCaseSpec.from_json(c.to_json()).fingerprint for c in first] == fingerprints


def test_fixtures_cover_every_role_in_every_department() -> None:
    fixtures = generate_fixtures(_four_scopes())
    departments = {d["key"]: d for d in fixtures["departments"]}
    assert departments["sales_team"]["parent_key"] == "sales"
    assert departments["sales"]["parent_key"] == "hq"
    assert all(d["manager_user_key"] == f"mgr_{key}" for key, d in departments.items())
    users = {u["key"]: u for u in fixtures["users"]}
    for index, role in enumerate(_four_scopes().roles):
        for department in departments:
            assert users[f"r{index}_{department}"]["app_roles"] == [role.code]
            assert users[f"r{index}_{department}"]["department_key"] == department


def test_scope_cases_follow_the_dsl_rules_for_all_four_scopes() -> None:
    cases = generate_platform_cases(_four_scopes())
    expected = {
        # 申請人 own：只看得到自己的
        "scope:applicant": {
            "own": True,
            "same_department": False,
            "child_department": False,
            "parent_department": False,
            "other_department": False,
        },
        # 主管 department（＋預設角色的 own）：本部門，不含下層
        "scope:manager": {
            "own": True,
            "same_department": True,
            "child_department": False,
            "parent_department": False,
            "other_department": False,
        },
        # 處長 department_tree：本部門與下層，不含上層與平行部門
        "scope:director": {
            "own": True,
            "same_department": True,
            "child_department": True,
            "parent_department": False,
            "other_department": False,
        },
        # 資訊部 all：全部
        "scope:it_staff": dict.fromkeys(
            ("own", "same_department", "child_department", "parent_department", "other_department"),
            True,
        ),
    }
    for scenario, visible in expected.items():
        case = _case(cases, scenario)
        assert case.type == "permission" and case.expected["visible"] == visible, scenario
        statuses = {
            step["path"].rsplit("{$", 1)[-1].rstrip("}"): step["expect"]["status"]
            for step in case.steps
            if step["method"] == "GET"
        }
        assert statuses == {k: [200 if v else 404] for k, v in visible.items()}


def test_permission_matrix_expectations() -> None:
    cases = generate_platform_cases(_four_scopes())
    manager = _case(cases, "actions:manager")
    methods = [(s["method"], s["expect"]["status"]) for s in manager.steps]
    # 主管有預設角色（申請人）的 create／read／update（own）；沒有 delete → 403
    assert methods == [
        ("POST", [201]),
        ("GET", [200]),
        ("GET", [200]),
        ("PATCH", [200]),
        ("DELETE", [403]),
    ]
    it_staff = _case(cases, "actions:it_staff")
    assert it_staff.steps[-1]["method"] == "DELETE" and it_staff.steps[-1]["expect"]["status"] == [
        200
    ]


def test_api_cases_check_crud_and_validation() -> None:
    cases = generate_platform_cases(_mvp())
    crud = _case(cases, "crud")
    assert [s["method"] for s in crud.steps] == ["POST", "GET", "GET", "PATCH", "DELETE"]
    assert crud.steps[0]["expect"]["status"] == [201]
    assert crud.steps[-1]["expect"]["status"] == [403]  # MVP 的申請人沒有 delete
    required = _case(cases, "validation:required")
    assert required.steps[0]["expect"]["status"] == [422]
    assert set(required.expected["required"]) == {
        "title",
        "category",
        "description",
        "estimated_hours",
    }
    formats = _case(cases, "validation:format")
    codes = {d["field"]: d["code"] for d in formats.expected["details"]}
    assert codes["category"] == "invalid_option"
    assert codes["estimated_hours"] == "invalid_type"
    assert codes["title"] == "too_long"
    assert codes["assignee"] == "user_inactive"
    assert codes["qa_unknown_field"] == "unknown_field"


def test_workflow_cases_cover_routing_allowed_denied_and_reject() -> None:
    cases = generate_platform_cases(_mvp())
    scenarios = {c.scenario for c in cases if c.type == "workflow"}
    assert "transition:submit:allowed" in scenarios
    assert "transition:submit:reject" in scenarios
    assert "transition:submit:conditional_steps" in scenarios
    # 送出的角色是 default（所有人都可以）→ 沒有「不允許的角色」案例
    assert "transition:submit:denied" not in scenarios
    assert "transition:assign:denied" in scenarios
    submit = _case(cases, "transition:submit:allowed")
    routed = [s for s in submit.steps if s["path"].endswith("/approvals")]
    assert routed[0]["as"] == "mgr_sales"  # 申請人部門的主管
    assert routed[0]["checks"][0]["op"] == "contains"
    conditional = _case(cases, "transition:submit:conditional_steps")
    approvers = [s["as"] for s in conditional.steps if s["path"].endswith("/approval/approve")]
    assert approvers == ["mgr_sales", "r1_sales"]  # 主管核准，再由資訊部人員評估
    reject = _case(cases, "transition:submit:reject")
    assert reject.steps[-1]["checks"][0]["value"] == "returned"
    denied = _case(cases, "transition:assign:denied")
    assert denied.steps[-1]["expect"]["status"] == [403]


def test_unbuildable_cases_are_skipped_with_a_reason() -> None:
    raw = mvp_example()
    work_request = raw["entities"][0]
    work_request["fields"].append(
        {"code": "code", "name": "代碼", "type": "string", "required": True, "pattern": "^(?=x)$"}
    )
    cases = generate_platform_cases(load_dsl(raw))
    crud = _case(cases, "crud")
    assert crud.skip_reason and crud.steps == ()


def test_unit_cases_only_for_code_services() -> None:
    assert generate_unit_cases({}) == []
    cases = generate_unit_cases({"report_page": "page", "report_api": "api"})
    assert [(c.target, c.scenario) for c in cases] == [
        ("report_api", "pytest"),
        ("report_page", "vitest"),
    ]
    assert all(c.type == "unit" and c.steps[0]["kind"] == "build_check" for c in cases)


def test_pattern_sampling_and_unique_variants() -> None:
    assert sample_for_pattern(r"^WR-[0-9]{4}$") == "WR-0000"
    assert unique_variant(r"^WR-[0-9]{4}$", "WR-0000", 42) == "WR-0042"
    assert unique_variant(r"^SN-[0-9]+$", "SN-0", 123) == "SN-123"
    with pytest.raises(UnbuildableError):
        sample_for_pattern("^(?=x)$")


# ---- 執行器 ----


@dataclass
class FakeRunner:
    responses: list[tuple[int, Any]]
    calls: list[tuple[str, str, str, Any]] = field(default_factory=list)
    build: tuple[ResultStatus, str] = ("passed", "引用建置 b1")

    async def request(self, user_key: str, method: str, path: str, body: Any) -> tuple[int, Any]:
        self.calls.append((user_key, method, path, body))
        return self.responses.pop(0)

    async def build_check(self, service: str, check: str) -> tuple[ResultStatus, str]:
        return self.build

    def user_id(self, key: str) -> str:
        return f"user-{key}"

    def department_id(self, key: str) -> str:
        return f"dept-{key}"


async def test_executor_substitutes_variables_and_checks() -> None:
    spec = TestCaseSpec(
        "api",
        "x",
        "crud",
        "x",
        (
            {
                "kind": "request",
                "as": "u1",
                "method": "POST",
                "path": "/entities/x/records",
                "body": {"owner": "$user:u1"},
                "expect": {"status": [201]},
                "save": {"rec": "data.id"},
                "checks": [{"path": "data.values.owner", "op": "equals", "value": "$user:u1"}],
            },
            {
                "kind": "request",
                "as": "u1",
                "method": "GET",
                "path": "/entities/x/records/{$rec}",
                "expect": {"status": [200]},
                "checks": [{"path": "data", "op": "contains_id", "value": "$rec"}],
            },
        ),
    )
    runner = FakeRunner(
        [
            (201, {"data": {"id": "r1", "values": {"owner": "user-u1"}}}),
            (200, {"data": [{"id": "r1"}]}),
        ]
    )
    outcome = await run_case(spec, runner)
    assert outcome.status == "passed", outcome.message
    assert runner.calls[1][2] == "/entities/x/records/r1"
    assert runner.calls[0][3] == {"owner": "user-u1"}

    runner = FakeRunner([(403, {"error": {"code": "FORBIDDEN", "message": "不可以"}})])
    outcome = await run_case(spec, runner)
    assert outcome.status == "failed"
    assert (
        outcome.message
        and "預期 HTTP 201，實際 403" in outcome.message
        and "FORBIDDEN" in outcome.message
    )
    assert outcome.excerpt and '"status": 403' in outcome.excerpt

    skipped = TestCaseSpec("api", "x", "s", "x", (), {"skip_reason": "做不到"})
    assert (await run_case(skipped, FakeRunner([]))).status == "skipped"
    unit = generate_unit_cases({"svc": "api"})[0]
    assert (await run_case(unit, FakeRunner([]))).status == "passed"
    failing = FakeRunner([], build=("failed", "pytest 沒有通過"))
    result = await run_case(unit, failing)
    assert result.status == "failed" and result.message == "pytest 沒有通過"


# ---- testing 階段 ----


@dataclass
class FakeQaRuntime:
    outcome: QaRunOutcome
    posted: list[str] = field(default_factory=list)
    saved: list[dict[str, Any]] = field(default_factory=list)
    logs: list[dict[str, Any]] = field(default_factory=list)

    async def run_qa(self) -> QaRunOutcome:
        return self.outcome

    async def save_stage_result(self, data: dict[str, Any]) -> None:
        self.saved.append(data)

    async def post_message(self, content: str) -> None:
        self.posted.append(content)

    async def log(self, entry_type: str, **data: Any) -> None:
        self.logs.append({"type": entry_type, **data})


def _outcome(status: str, failed: int = 0, **extra: Any) -> QaRunOutcome:
    summary = {
        "total": 30,
        "passed": 30 - failed,
        "failed": failed,
        "error": 0,
        "skipped": 0,
        "by_type": {
            "api": {"total": 30, "passed": 30 - failed, "failed": failed, "error": 0, "skipped": 0}
        },
        "failed_cases": [{"title": f"案例 {i}", "type": "api"} for i in range(min(failed, 20))],
    }
    return QaRunOutcome(uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), 3, status, summary, **extra)


async def test_testing_stage_passes() -> None:
    runtime = FakeQaRuntime(_outcome("passed"))
    result = await run_testing_stage(cast(Any, runtime))
    assert result.summary.startswith("v3 QA 測試通過")
    assert result.data["qa_status"] == "passed" and result.data["qa_url"].endswith(
        f"?tab=tests&run={runtime.outcome.qa_run_id}"
    )
    assert runtime.posted and runtime.saved == []


async def test_testing_stage_failure_lists_cases_and_keeps_result() -> None:
    runtime = FakeQaRuntime(_outcome("failed", failed=25))
    with pytest.raises(AgentError) as raised:
        await run_testing_stage(cast(Any, runtime))
    assert raised.value.code == "QA_FAILED"
    assert "案例 0" in raised.value.message and "案例 19" in raised.value.message
    assert "案例 20" not in raised.value.message and "…" in raised.value.message
    assert str(runtime.outcome.qa_run_id) in raised.value.message
    assert runtime.saved[0]["qa_status"] == "failed"
    assert runtime.saved[0]["qa_summary"]["failed"] == 25


async def test_testing_stage_environment_error() -> None:
    runtime = FakeQaRuntime(
        _outcome("error", error_code="QA_ENVIRONMENT_UNAVAILABLE", error_message="無法連線")
    )
    with pytest.raises(AgentError) as raised:
        await run_testing_stage(cast(Any, runtime))
    assert raised.value.code == "QA_ENVIRONMENT_UNAVAILABLE" and "無法連線" in raised.value.message


def test_testing_is_the_last_stage_and_platform_logic() -> None:
    assert STAGES[-1].key == "testing" and STAGES[-1].agent_code == "A09"
    assert STAGES[-1].kind == "agent" and STAGES[-1].implemented
    assert [s.key for s in DEFERRED_STAGES] == ["security"]
    plan = plan_generation()
    assert plan.stages[-1].stage == "testing" and plan.stages[-1].runnable
    definition = agent_for_stage("testing")
    assert definition is not None and definition.code == "A09"
    assert definition.qa_stage and not definition.uses_model and definition.tools == ()
    assert definition.model_tools == ()
    assert "A09" not in AGENT_TOOLS


def test_plan_does_not_mutate_dsl() -> None:
    raw = mvp_example()
    dsl = load_dsl(copy.deepcopy(raw))
    plan_fixtures(dsl)
    generate_platform_cases(dsl)
    assert dsl.to_json() == load_dsl(raw).to_json()
