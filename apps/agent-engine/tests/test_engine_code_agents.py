"""A05／A06／A07 與程式碼工具（#53）：假 Provider＋FakeGitClient＋FakeSandbox 跑完整子圖。

只看對外行為：feature branch 上的檔案與 commit、PR、建置結果、執行日誌、送給模型的內容。
worker／資料庫整合（SSE、任務狀態、PR 意見 API）在 apps/api/tests/test_code_agents.py。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import pytest

from jb_one_agents.agents import AGENT_DEFINITIONS, AgentError, agent_for_stage
from jb_one_agents.agents.architect.contract import parse_service_contract
from jb_one_agents.agents.backend import run_backend_agent
from jb_one_agents.agents.code import AWAITING_MERGE, CodeContext, Revision, run_build_stage
from jb_one_agents.agents.database import run_database_agent
from jb_one_agents.agents.frontend import run_frontend_agent
from jb_one_agents.testing import (
    InMemoryCodeRuntime,
    code_turn,
    sample_api_code,
    sample_api_service,
    sample_contract,
    sample_migration,
    sample_page_code,
    sample_page_service,
    tool_turn,
)
from jb_one_agents.tools import TOOLS
from jb_one_agents.tools.code import (
    CODE_TOOL_NAMES,
    CodeTools,
    ToolDeniedError,
    ToolInputError,
    ToolScope,
    feature_branch,
    model_tool_definitions,
)
from jb_one_codegen import MANIFEST_FILENAME
from jb_one_git.testing import FakeGitClient
from jb_one_llm import ToolResultBlock
from jb_one_llm.testing import FakeProvider, FakeStep, make_test_gateway
from jb_one_sandbox.testing import FakeSandbox, Script

API = "workhour_report"
PAGE = "workhour_page"
PHONE = "0912345678"


@dataclass
class Bench:
    rt: InMemoryCodeRuntime
    fake: FakeProvider
    git: FakeGitClient
    sandbox: FakeSandbox

    @property
    def repo(self) -> str:
        return self.rt.repo

    def branch(self, service: str = API) -> str:
        return feature_branch(self.rt.task_ref, service)

    def files(self, service: str = API) -> dict[str, str]:
        return self.git.repo(self.repo).branches[self.branch(service)].files

    def tool_logs(self, tool: str | None = None) -> list[dict[str, Any]]:
        return [
            e for e in self.rt.logs if e["type"] == "tool" and (tool is None or e["tool"] == tool)
        ]

    def use(self, stage: str, agent_code: str) -> None:
        self.rt.stage = stage
        self.rt.agent_code = agent_code


async def bench(
    steps: list[FakeStep],
    *services: dict[str, Any],
    scripts: dict[Any, Script] | None = None,
    retries: int = 3,
    main_files: dict[str, str | None] | None = None,
) -> Bench:
    git = FakeGitClient()
    info = await git.create_repo("workhour_ab12cd")
    if main_files:  # 既有服務：先放進 main（之後才上分支保護）
        await git.commit_files(info.full_name, "main", main_files, "existing service")
    await git.protect_branch(info.full_name, "main", required_status_contexts=("jb-one/checks",))
    sandbox = FakeSandbox(scripts=scripts or {})
    fake = FakeProvider(list(steps))
    rt = InMemoryCodeRuntime(
        make_test_gateway(providers=[fake]),
        git=git,
        runner_factory=sandbox.factory,
        contract=parse_service_contract(sample_contract(*(services or (sample_api_service(),)))),
        repo=info.full_name,
        app_code="workhour_ab12cd",
        retries=retries,
        budget_tokens=200_000,
    )
    return Bench(rt, fake, git, sandbox)


# ---- 一個 api 服務：A05 → A06 → 建置與檢查 ----


async def test_api_service_migration_code_pr_and_build_pass() -> None:
    b = await bench(
        [code_turn(sample_migration(), "建立 weekly_hours"), code_turn(sample_api_code())]
    )

    b.use("database", "A05")
    database = await run_database_agent(b.rt)
    assert database.data["code_database"][0]["status"] == "written"
    b.use("backend", "A06")
    backend = await run_backend_agent(b.rt)
    b.use("build", "A11")
    build = await run_build_stage(b.rt)

    # feature branch：模板骨架＋manifest＋A05 的 migration＋A06 的程式碼；main 不動
    branch = b.branch()
    assert branch == f"ai/{b.rt.task_ref}/{API}"
    files = b.files()
    assert f"{API}/migrations/versions/0001_weekly_hours.py" in files
    assert (
        f"{API}/service/routes/contract.py" in files
        and "v1" in files[f"{API}/service/routes/contract.py"]
    )
    assert f"{API}/Dockerfile" in files and MANIFEST_FILENAME in files
    manifest = json.loads(files[MANIFEST_FILENAME])
    assert [s["name"] for s in manifest["services"]] == [API]
    assert set(b.git.repo(b.repo).branches["main"].files) == {"README.md"}

    # PR：feature branch → main，描述含合約摘要
    [pull] = b.git.repo(b.repo).pulls.values()
    assert (pull.head, pull.base, pull.state, pull.merged) == (branch, "main", "open", False)
    assert pull.title.startswith(f"feat({API})")
    assert (
        "服務合約 v1" in pull.body
        and "/reports/weekly" in pull.body
        and "weekly_hours" in pull.body
    )
    assert b.rt.pr_events == [(API, b.rt.states[API])]

    # 建置 passed（trigger 等同 agent：由工具觸發），建置與檢查階段 → 待合併
    [outcome] = b.rt.builds
    assert outcome.passed and outcome.attempt == 1 and outcome.commit == pull_head(b)
    assert backend.data["code_backend"][0]["status"] == "passed"
    assert build.data["code_status"] == AWAITING_MERGE
    assert build.data["pull_requests"][0]["pr_number"] == pull.number

    # 每次工具呼叫都寫進執行日誌（不含檔案內容）
    tools = {e["tool"] for e in b.tool_logs()}
    assert {"repo.write_files", "repo.read_tree", "repo.open_pr", "sandbox.run_checks"} <= tools
    write = next(e for e in b.tool_logs("repo.write_files") if e.get("source") != "template")
    assert write["status"] == "ok" and write["branch"] == branch
    assert all(
        "content" not in json.dumps(e) or "contract.py" in json.dumps(e) for e in b.tool_logs()
    )
    # 模型呼叫的 metadata 帶 stage 與 service
    request = b.fake.requests[-1]
    assert (request.metadata.stage, request.metadata.service) == ("backend", API)


def pull_head(b: Bench) -> str:
    return b.git.repo(b.repo).branches[b.branch()].head


async def test_page_service_uses_frontend_agent_and_api_contract() -> None:
    b = await bench([code_turn(sample_page_code())], sample_api_service(), sample_page_service())
    b.use("frontend", "A07")
    result = await run_frontend_agent(b.rt)
    assert [r["service"] for r in result.data["code_frontend"]] == [PAGE]
    assert f"{PAGE}/app/reports/page.tsx" in b.files(PAGE)
    assert b.sandbox.calls[0] == f"build:{PAGE}"
    # page 的 PR 只動自己的目錄（＋完整的 manifest）
    assert not any(p.startswith(f"{API}/") for p in b.files(PAGE))
    manifest = json.loads(b.files(PAGE)[MANIFEST_FILENAME])
    assert [s["name"] for s in manifest["services"]] == [PAGE, API]


async def test_no_service_of_kind_succeeds_without_model_calls() -> None:
    b = await bench([], sample_api_service(tables=[]))
    b.use("frontend", "A07")
    assert (await run_frontend_agent(b.rt)).data == {"code_frontend": []}
    b.use("database", "A05")
    assert (await run_database_agent(b.rt)).data == {"code_database": []}
    assert b.fake.calls == 0 and b.sandbox.calls == []


# ---- 自動修正迴圈 ----


async def test_first_check_fails_then_fix_passes_with_masked_instruction() -> None:
    failing = Script(failed_checks={"pytest": f"2 個測試失敗：聯絡人 {PHONE} 的資料格式錯誤"})
    b = await bench(
        [
            code_turn(sample_api_code()),
            code_turn(sample_api_code(note="v2"), "修正測試", call_id="fix"),
        ],
        sample_api_service(tables=[]),
        scripts={(API, 1): failing},
    )
    b.use("backend", "A06")
    result = await run_backend_agent(b.rt)

    report = result.data["code_backend"][0]
    assert report["status"] == "passed" and report["attempt"] == 2 and report["fix_rounds"] == 1
    assert [o.attempt for o in b.rt.builds] == [1, 2]
    assert [o.status for o in b.rt.builds] == ["failed", "passed"]
    # 修正指令含失敗項目；送出前已遮罩（執行日誌與送給模型的內容都看不到原始電話）
    [fix] = [e for e in b.rt.logs if e["type"] == "fix"]
    assert fix["failed_checks"] == ["pytest"] and fix["attempt"] == 1
    assert "pytest" in fix["instruction"] and "[手機]" in fix["instruction"]
    assert PHONE not in json.dumps(b.rt.logs, ensure_ascii=False)
    fix_prompt = b.fake.requests[1].messages[0].content
    assert isinstance(fix_prompt, str) and "pytest" in fix_prompt and PHONE not in fix_prompt
    assert "v2" in b.files()[f"{API}/service/routes/contract.py"]
    assert len(b.git.repo(b.repo).pulls) == 1  # 修正在同一個 PR


async def test_checks_keep_failing_beyond_rounds_needs_human() -> None:
    b = await bench(
        [code_turn(sample_api_code(), call_id=f"t{i}") for i in range(4)],
        sample_api_service(tables=[]),
        scripts={API: Script(failed_checks={"mypy": "型別錯誤：service/main.py:3"})},
        retries=2,
    )
    b.use("backend", "A06")
    with pytest.raises(AgentError) as info:
        await run_backend_agent(b.rt)
    assert info.value.code == "CODE_CHECKS_FAILED"
    assert [o.attempt for o in b.rt.builds] == [1, 2, 3]  # 第 1 次＋修正 2 輪
    assert b.fake.calls == 3
    [pull] = b.git.repo(b.repo).pulls.values()
    assert pull.state == "open" and not pull.merged  # PR 保留、不合併
    assert "需要人處理" in b.rt.posted[-1] and "mypy" in b.rt.posted[-1]
    assert f"PR #{pull.number}" in b.rt.posted[-1]


async def test_platform_error_is_not_sent_back_to_agent() -> None:
    b = await bench(
        [code_turn(sample_api_code())],
        sample_api_service(tables=[]),
        scripts={API: Script(unavailable="Docker 連不上")},
    )
    b.use("backend", "A06")
    with pytest.raises(AgentError) as info:
        await run_backend_agent(b.rt)
    assert info.value.code == "CODE_BUILD_PLATFORM_ERROR"
    assert b.fake.calls == 1  # 沒有修正輪


async def test_retry_after_failure_starts_new_fix_cycle_without_rewriting() -> None:
    b = await bench(
        [code_turn(sample_api_code()), code_turn(sample_api_code(note="v3"), call_id="retry")],
        sample_api_service(tables=[]),
        scripts={(API, 1): Script(failed_checks={"ruff": "E501"})},
        retries=0,
    )
    b.use("backend", "A06")
    with pytest.raises(AgentError):
        await run_backend_agent(b.rt)
    b.rt.retries = 1  # 重新執行（IT Admin 調高輪數）
    result = await run_backend_agent(b.rt)
    assert result.data["code_backend"][0]["attempt"] == 2
    assert b.fake.calls == 2  # 第二次直接進修正，不重寫


# ---- PR 意見 ----


async def test_owner_comment_runs_revision_with_new_commit() -> None:
    b = await bench(
        [code_turn(sample_api_code()), code_turn(sample_api_code(note="依意見"), call_id="rev")],
        sample_api_service(tables=[]),
    )
    b.use("backend", "A06")
    await run_backend_agent(b.rt)
    first_head = pull_head(b)
    commits = len(b.git.repo(b.repo).commits)

    b.rt.revisions[API] = [Revision("r1", API, f"Excel 欄位改成中文；有問題打 {PHONE}", "owner")]
    result = await run_backend_agent(b.rt)

    assert pull_head(b) != first_head and len(b.git.repo(b.repo).commits) == commits + 1
    assert "依意見" in b.files()[f"{API}/service/routes/contract.py"]
    assert result.data["code_backend"][0]["attempt"] == 2
    assert b.rt.completed_revisions == ["r1"]
    prompt = b.fake.requests[-1].messages[0].content
    assert isinstance(prompt, str) and "Excel 欄位改成中文" in prompt and PHONE not in prompt
    assert len(b.git.repo(b.repo).pulls) == 1


async def test_passed_service_without_changes_is_skipped() -> None:
    b = await bench([code_turn(sample_api_code())], sample_api_service(tables=[]))
    b.use("backend", "A06")
    await run_backend_agent(b.rt)
    again = await run_backend_agent(b.rt)
    assert again.data["code_backend"][0]["status"] == "skipped"
    assert b.fake.calls == 1 and len(b.rt.builds) == 1


# ---- 工具邊界 ----


def _scope(
    b: Bench,
    *,
    prefixes: tuple[str, ...] = (f"{API}/",),
    allowed: tuple[str, ...] = CODE_TOOL_NAMES,
) -> ToolScope:
    return ToolScope(b.repo, b.branch(), API, "api", prefixes, allowed)


async def _context(b: Bench) -> CodeContext:
    context: CodeContext = await b.rt.load_code_context()
    return context


async def test_write_to_main_or_other_branch_is_denied_and_logged() -> None:
    b = await bench([])
    tools = CodeTools(b.rt, b.git, _scope(b), await _context(b))
    for branch in ("main", f"ai/{b.rt.task_ref}/other_service", "feature/x"):
        with pytest.raises(ToolDeniedError):
            await tools.write_files({f"{API}/a.py": "x = 1\n"}, "feat: x", branch=branch)
    assert set(b.git.repo(b.repo).branches) == {"main"}
    assert b.git.calls.count("commit_files") == 0
    denied = [e for e in b.tool_logs("repo.write_files") if e["status"] == "denied"]
    assert [e["branch"] for e in denied] == [
        "main",
        f"ai/{b.rt.task_ref}/other_service",
        "feature/x",
    ]
    # 自己的 feature branch 可以寫
    commit = await tools.write_files({f"{API}/a.py": "x = 1\n"}, "feat: x")
    assert commit.branch == b.branch()
    with pytest.raises(ValueError, match="feature branch"):
        ToolScope(b.repo, "main", API, "api", (f"{API}/",), CODE_TOOL_NAMES)


async def test_paths_and_migration_schema_are_restricted() -> None:
    b = await bench([])
    context = await _context(b)
    tools = CodeTools(b.rt, b.git, _scope(b), context)
    for path in ("other_service/x.py", MANIFEST_FILENAME, f"{API}/../x.py", "/etc/passwd"):
        with pytest.raises((ToolDeniedError, ToolInputError)):
            await tools.write_files({path: "x"}, "x")
    database = CodeTools(
        b.rt,
        b.git,
        _scope(b, prefixes=(f"{API}/migrations/versions/", f"{API}/tests/synthetic_data.py")),
        context,
    )
    with pytest.raises(ToolDeniedError):
        await database.write_files({f"{API}/service/main.py": "x"}, "x")
    for bad in (
        'op.create_table("t", schema="public")',
        'op.execute("CREATE SCHEMA hr")',
        "SET search_path TO public",
    ):
        with pytest.raises(ToolInputError, match="schema"):
            await database.write_files({f"{API}/migrations/versions/0001_x.py": bad}, "x")
    ok = await database.write_files(sample_migration(), "feat: migration")
    assert ok.branch == b.branch()


async def test_agent_without_tool_cannot_use_it() -> None:
    b = await bench([])
    tools = CodeTools(b.rt, b.git, _scope(b, allowed=("repo.read_tree",)), await _context(b))
    with pytest.raises(ToolDeniedError):
        await tools.write_files({f"{API}/a.py": "x"}, "x")
    with pytest.raises(ToolDeniedError):
        await tools.call_model_tool("sandbox_run_checks", {})  # 流程專用，不交給模型
    with pytest.raises(ToolDeniedError):
        await tools.call_model_tool("shell_exec", {"command": "ls"})


async def test_model_attempt_to_write_main_gets_error_result_then_continues() -> None:
    b = await bench(
        [
            code_turn(sample_api_code(), call_id="main", branch="main"),
            code_turn(sample_api_code(note="ok"), call_id="ok"),
        ],
        sample_api_service(tables=[]),
    )
    b.use("backend", "A06")
    await run_backend_agent(b.rt)
    retry_turn = b.fake.requests[1].messages[-1].content
    assert isinstance(retry_turn, list)
    errors = [b for b in retry_turn if isinstance(b, ToolResultBlock) and b.is_error]
    assert any("feature branch" in str(block.content) for block in errors)
    assert set(b.git.repo(b.repo).branches["main"].files) == {"README.md"}


def test_tool_lists_have_no_database_shell_or_network_tools() -> None:
    forbidden = (
        "sql",
        "db",
        "database",
        "shell",
        "exec",
        "bash",
        "command",
        "http",
        "fetch",
        "url",
        "network",
        "curl",
    )
    names = set(TOOLS)
    for definition in AGENT_DEFINITIONS.values():
        names |= set(definition.tools) | set(definition.model_tools)
    model_names = {d.name for d in model_tool_definitions(CODE_TOOL_NAMES)}
    for name in names | model_names:
        tokens = name.replace(".", "_").split("_")
        assert not any(token in forbidden for token in tokens), name
    assert set(CODE_TOOL_NAMES) == {
        "repo.read_tree",
        "repo.read_file",
        "repo.write_files",
        "repo.open_pr",
        "sandbox.run_checks",
        "sandbox.read_result",
        "contract.read",
        "dsl.read",
    }
    assert model_names == {
        "repo_read_tree",
        "repo_read_file",
        "repo_write_files",
        "sandbox_read_result",
        "contract_read",
        "dsl_read",
    }
    database = agent_for_stage("database")
    assert database is not None and "repo.open_pr" not in database.tools
    assert "sandbox.run_checks" not in database.tools
    for stage in ("database", "backend", "frontend", "build"):
        found = agent_for_stage(stage)
        assert found is not None and found.code_stage


async def test_turn_limit_stops_agent() -> None:
    b = await bench(
        [tool_turn("repo_read_tree", {}, call_id=f"t{i}") for i in range(3)],
        sample_api_service(tables=[]),
    )
    b.rt.turns = 3
    b.use("backend", "A06")
    with pytest.raises(AgentError) as info:
        await run_backend_agent(b.rt)
    assert info.value.code == "AI_CODE_TURNS_EXCEEDED"
    assert b.fake.calls == 3 and b.sandbox.calls == []


async def test_token_budget_exhausted_stops_before_next_call() -> None:
    from jb_one_llm import BudgetExceededError

    b = await bench(
        [tool_turn("repo_read_tree", {}, call_id=f"t{i}") for i in range(5)],
        sample_api_service(tables=[]),
    )
    b.rt.budget_tokens = 900
    b.use("backend", "A06")
    with pytest.raises(BudgetExceededError):
        await run_backend_agent(b.rt)
    assert b.fake.calls == 1 and b.sandbox.calls == []


# ---- 修改既有服務（reviewer 阻擋 1、2）----


def _existing_main(contract_service: dict[str, Any]) -> dict[str, str | None]:
    """main 上已有這個服務（模板＋一個 migration）與相同的 manifest。"""
    from jb_one_codegen import manifest_entry, render_manifest, render_service

    contract = parse_service_contract(sample_contract(contract_service)).services[0]
    files: dict[str, str | None] = dict(
        render_service(contract.kind, contract.name, contract.codegen_contract())
    )
    files[MANIFEST_FILENAME] = render_manifest(
        [manifest_entry(contract.kind, contract.name, contract.codegen_contract())]
    )
    files[f"{API}/migrations/versions/0001_init.py"] = (
        '"""init"""\nrevision = "0001"\ndown_revision = None\n'
    )
    return files


async def test_existing_service_is_modified_on_branch_from_main() -> None:
    service = sample_api_service(change="existing")
    new_migration = {
        f"{API}/migrations/versions/0002_weekly_hours.py": (
            'revision = "0002"\ndown_revision = "0001"\n'
        )
    }
    b = await bench(
        [code_turn(new_migration, "補 weekly_hours"), code_turn(sample_api_code(note="改"))],
        service,
        main_files=_existing_main(service),
    )
    b.use("database", "A05")
    database = await run_database_agent(b.rt)
    # main 上原有的 migration 不算「已寫過」：A05 照樣執行並接在最新的 migration 後面
    assert database.data["code_database"][0]["status"] == "written"
    migration_prompt = b.fake.requests[0].messages[0].content
    assert isinstance(migration_prompt, str) and "0001_init.py" in migration_prompt
    b.use("backend", "A06")
    backend = await run_backend_agent(b.rt)
    assert backend.data["code_backend"][0]["status"] == "passed"
    files = b.files()
    assert f"{API}/migrations/versions/0002_weekly_hours.py" in files
    assert "改" in files[f"{API}/service/routes/contract.py"]
    implement_prompt = b.fake.requests[1].messages[0].content
    assert isinstance(implement_prompt, str) and "既有服務" in implement_prompt
    [pull] = b.git.repo(b.repo).pulls.values()
    assert pull.head == b.branch()


async def test_existing_service_without_new_tables_may_write_nothing() -> None:
    service = sample_api_service(change="existing")
    b = await bench(
        [
            FakeStep.reply(
                "",
                tool_calls=[("done", "submit_work", {"summary": "資料表都已存在"})],
            )
        ],
        service,
        main_files=_existing_main(service),
    )
    b.use("database", "A05")
    result = await run_database_agent(b.rt)
    assert result.data["code_database"][0]["status"] == "unchanged"
    assert set(b.git.repo(b.repo).branches) == {"main"}


# ---- 受保護的檔案（reviewer 阻擋 3）----


async def test_platform_files_inside_service_are_protected() -> None:
    b = await bench([])
    tools = CodeTools(b.rt, b.git, _scope(b), await _context(b))
    for name in (
        "service/signature.py",
        "service/auth.py",
        "service/main.py",
        "service/settings.py",
        "Dockerfile",
        "migrations/env.py",
        "alembic.ini",
        "pyproject.toml",
        "tests/test_signature.py",
    ):
        with pytest.raises(ToolDeniedError, match="平台負責"):
            await tools.write_files({f"{API}/{name}": "x = 1\n"}, "x")
        with pytest.raises(ToolDeniedError):
            await tools.write_files({f"{API}/{name}": None}, "x")  # 刪除也不行
    page = CodeTools(
        b.rt,
        b.git,
        ToolScope(b.repo, b.branch(PAGE), PAGE, "page", (f"{PAGE}/",), CODE_TOOL_NAMES),
        await _context(b),
    )
    for name in (
        "proxy.ts",
        "lib/signature.ts",
        "lib/api-client.ts",
        "package.json",
        "tsconfig.json",
    ):
        with pytest.raises(ToolDeniedError):
            await page.write_files({f"{PAGE}/{name}": "x"}, "x")
    assert b.git.calls.count("commit_files") == 0
    # 服務自己的程式碼可以寫
    ok = await tools.write_files({f"{API}/service/routes/contract.py": "x = 1\n"}, "feat: x")
    assert ok.branch == b.branch()


# ---- Agent 停用（reviewer 阻擋 4）----


async def test_disabled_agent_without_work_succeeds_with_work_fails() -> None:
    b = await bench([], sample_api_service(tables=[]))
    b.rt.enabled = False
    b.use("frontend", "A07")
    assert (await run_frontend_agent(b.rt)).data == {"code_frontend": []}
    b.use("database", "A05")
    assert (await run_database_agent(b.rt)).data == {"code_database": []}
    b.use("backend", "A06")
    with pytest.raises(AgentError) as info:
        await run_backend_agent(b.rt)
    assert info.value.code == "AI_AGENT_DISABLED"
    assert b.fake.calls == 0


# ---- 平台錯誤後重新執行：不重寫，直接重跑檢查 ----


async def test_retry_after_platform_error_rechecks_without_rewriting() -> None:
    b = await bench(
        [code_turn(sample_api_code())],
        sample_api_service(tables=[]),
        scripts={(API, 1): Script(unavailable="Docker 連不上")},
    )
    b.use("backend", "A06")
    with pytest.raises(AgentError):
        await run_backend_agent(b.rt)
    result = await run_backend_agent(b.rt)
    assert result.data["code_backend"][0]["attempt"] == 2
    assert b.fake.calls == 1  # 第二次沒有呼叫模型
