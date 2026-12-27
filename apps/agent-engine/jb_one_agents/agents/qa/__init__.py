"""A09 QA（P5-b1 #75）：平台依 Application DSL 自動產生測試、執行與 `testing` 階段（平台邏輯，
不呼叫模型）。模型產生案例、Playwright E2E、失敗自動修正迴圈屬於 P5-b2（#140）。"""

from jb_one_agents.agents.qa.executor import CaseOutcome, CaseRunner, run_case
from jb_one_agents.agents.qa.generator import (
    generate_fixtures,
    generate_platform_cases,
    generate_unit_cases,
)
from jb_one_agents.agents.qa.model import CASE_TYPE_LABELS, CASE_TYPES, TestCaseSpec
from jb_one_agents.agents.qa.stage import (
    QA_AGENT_CODE,
    QA_STEP_LABELS,
    QaRunOutcome,
    QaStageRuntime,
    run_testing_stage,
)

__all__ = [
    "CASE_TYPES",
    "CASE_TYPE_LABELS",
    "QA_AGENT_CODE",
    "QA_STEP_LABELS",
    "CaseOutcome",
    "CaseRunner",
    "QaRunOutcome",
    "QaStageRuntime",
    "TestCaseSpec",
    "generate_fixtures",
    "generate_platform_cases",
    "generate_unit_cases",
    "run_case",
    "run_testing_stage",
]
