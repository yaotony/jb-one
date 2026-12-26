"""程式碼階段的 Agent 工具（#53；ADR-0005：工具清單是 Agent 的資安邊界，定義在程式碼裡）。

| 工具 | 交給模型 | 作用 |
|---|---|---|
| `repo.read_tree` | 是 | 列出應用 repo 某個 ref 的檔案（預設：服務的 feature branch） |
| `repo.read_file` | 是 | 讀應用 repo 的文字檔 |
| `repo.write_files` | 是 | 在**這個任務、這個服務的 feature branch** 做一個 commit；
  寫 main 或其他分支一律拒絕；
  路徑只能在 Agent 可寫的範圍（A05 只有 migration 與合成資料，A06／A07 是服務目錄） |
| `repo.open_pr` | 否（流程呼叫） | feature branch → main 開 PR（描述含合約摘要） |
| `sandbox.run_checks` | 否（流程呼叫） | 觸發 #51 的建置與品質檢查（trigger=agent）並等結果 |
| `sandbox.read_result` | 是 | 讀這個服務最近一次建置的結果（失敗項目與重點錯誤） |
| `contract.read` | 是 | 讀已確認的服務合約（這個服務的部分、整份摘要、它呼叫的 api 服務端點） |
| `dsl.read` | 是 | 讀已確認的 Application DSL（沒有就回 available=false） |

**沒有** shell、資料庫、網路（HTTP）工具；Agent 碰不到 Docker、Sandbox runner、平台資料庫或
任何應用資料（ADR-0004）。所有實作都透過注入的 `GitClient`（只限這個 repo 的 Agent token）與
`CodeRuntime.run_build`（sandbox-worker 執行），所以測試用 `FakeGitClient`＋假 runner 就能驗證。

每次工具呼叫（成功、拒絕、參數錯誤）都寫進 `agent_executions.log`（`type="tool"`），只記工具名稱、
路徑、大小與結果，不記檔案內容。

模型看到的工具名稱不能有 `.`（Anthropic 的工具名稱規則），所以 `repo.read_tree` 對模型叫
`repo_read_tree`，以此類推（`MODEL_TOOL_NAMES`）。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from jb_one_codegen import MANIFEST_FILENAME as MANIFEST_PATH
from jb_one_git import (
    CommitInfo,
    GitClient,
    GitConflictError,
    GitError,
    GitNotFoundError,
    PullRequest,
)
from jb_one_llm import ToolDefinition

if TYPE_CHECKING:
    from jb_one_agents.agents.code.ports import BuildOutcome, CodeContext, CodeRuntime

REPO_READ_TREE = "repo.read_tree"
REPO_READ_FILE = "repo.read_file"
REPO_WRITE_FILES = "repo.write_files"
REPO_OPEN_PR = "repo.open_pr"
SANDBOX_RUN_CHECKS = "sandbox.run_checks"
SANDBOX_READ_RESULT = "sandbox.read_result"
CONTRACT_READ = "contract.read"
DSL_READ = "dsl.read"

CODE_TOOL_NAMES: tuple[str, ...] = (
    REPO_READ_TREE,
    REPO_READ_FILE,
    REPO_WRITE_FILES,
    REPO_OPEN_PR,
    SANDBOX_RUN_CHECKS,
    SANDBOX_READ_RESULT,
    CONTRACT_READ,
    DSL_READ,
)
# 由流程（LangGraph 節點）呼叫、不交給模型的工具
INTERNAL_CODE_TOOLS: frozenset[str] = frozenset({REPO_OPEN_PR, SANDBOX_RUN_CHECKS})
MODEL_TOOL_NAMES: dict[str, str] = {name: name.replace(".", "_") for name in CODE_TOOL_NAMES}
TOOL_BY_MODEL_NAME: dict[str, str] = {model: name for name, model in MODEL_TOOL_NAMES.items()}

FEATURE_BRANCH_PREFIX = "ai/"
MAX_FILES_PER_WRITE = 40
MAX_FILE_BYTES = 200_000
MAX_READ_CHARS = 60_000
MAX_TREE_ENTRIES = 2_000
MAX_PATH_LENGTH = 300
_COMMIT_MESSAGE_LIMIT = 200
# 服務裡平台負責的檔案：簽章與驗章、非 root 的 Dockerfile、migration 環境（search_path）、
# 品質檢查設定與模板測試。Agent 改了它們就能繞過驗章或讓檢查失效，所以工具層直接拒絕（含刪除）。
_PROTECTED_FILES: dict[str, tuple[str, ...]] = {
    "api": (
        "Dockerfile",
        ".dockerignore",
        "pyproject.toml",
        "alembic.ini",
        "migrations/env.py",
        "migrations/script.py.mako",
        "service/main.py",
        "service/settings.py",
        "service/signature.py",
        "service/auth.py",
        "tests/test_health.py",
        "tests/test_openapi.py",
        "tests/test_signature.py",
    ),
    "page": (
        "Dockerfile",
        ".dockerignore",
        "package.json",
        "tsconfig.json",
        "eslint.config.mjs",
        "vitest.config.ts",
        "proxy.ts",
        "lib/signature.ts",
        "lib/config.ts",
        "lib/identity.ts",
        "lib/api-client.ts",
        "test/signature.test.ts",
        "test/proxy.test.ts",
        "test/api-client.test.ts",
        "test/health.test.ts",
    ),
}


def protected_paths(service: str, kind: str) -> tuple[str, ...]:
    """這個服務裡 Agent 不能寫或刪的檔案（repo 根目錄相對路徑）。"""
    return tuple(f"{service}/{name}" for name in _PROTECTED_FILES.get(kind, ()))


# migration 只能動應用自己的 schema：不准建／刪 schema、切 search_path、指定別的 schema
_SCHEMA_ESCAPE = re.compile(
    r"\bcreate\s+schema\b|\bdrop\s+schema\b|\balter\s+schema\b|search_path|\bschema\s*=",
    re.IGNORECASE,
)


class ToolError(Exception):
    """工具呼叫失敗；`message` 會以 tool_result(is_error) 回給模型（人話，不含秘密）。"""

    code = "TOOL_ERROR"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class ToolDeniedError(ToolError):
    """越權：寫 main 或別的分支、寫可寫範圍以外的路徑、用了這個 Agent 沒有的工具。"""

    code = "TOOL_DENIED"


class ToolInputError(ToolError):
    """參數不合格（路徑格式、檔案太大、migration 想切換 schema…）。"""

    code = "TOOL_INVALID_INPUT"


@dataclass(frozen=True)
class ToolScope:
    """一個 Agent 處理一個服務時的工具範圍。

    - `branch`：唯一可以寫入的分支（`ai/<任務 id>/<服務>`）
    - `write_prefixes`：可寫路徑；以 `/` 結尾是目錄，否則是單一檔案
    - `allowed`：這個 Agent 可以用的工具（`AgentDefinition.tools`）
    - `protected`：可寫範圍內仍然不能寫或刪的檔案（預設：`protected_paths(service, kind)`）
    """

    repo: str
    branch: str
    service: str
    kind: str
    write_prefixes: tuple[str, ...]
    allowed: tuple[str, ...]
    protected: tuple[str, ...] | None = None

    @property
    def protected_files(self) -> tuple[str, ...]:
        if self.protected is not None:
            return self.protected
        return protected_paths(self.service, self.kind)

    def __post_init__(self) -> None:
        if not self.branch.startswith(FEATURE_BRANCH_PREFIX) or self.branch == "main":
            raise ValueError(f"工具只能綁定 feature branch（{FEATURE_BRANCH_PREFIX}…）")


def feature_branch(task_ref: str, service: str) -> str:
    """任務的 feature branch：`ai/<父任務 id>/<服務名稱>`（一個服務一個分支、一個 PR）。"""
    return f"{FEATURE_BRANCH_PREFIX}{task_ref}/{service}"


def _normalize_path(path: object) -> str:
    if not isinstance(path, str) or not path.strip():
        raise ToolInputError("path 必須是非空字串")
    if len(path) > MAX_PATH_LENGTH:
        raise ToolInputError(f"path 超過 {MAX_PATH_LENGTH} 字")
    if path.startswith("/") or "\\" in path or "\x00" in path:
        raise ToolInputError(f"path 必須是 repo 根目錄相對的 POSIX 路徑：{path}")
    if any(part in ("", ".", "..") for part in path.split("/")):
        raise ToolInputError(f"path 不能有空段落、. 或 ..：{path}")
    return path


def _summary(text: str, limit: int = 200) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


class CodeTools:
    """一個 Agent、一個服務的工具實例（`ToolScope` 決定範圍）。"""

    def __init__(
        self, runtime: CodeRuntime, git: GitClient, scope: ToolScope, context: CodeContext
    ) -> None:
        self._rt = runtime
        self._git = git
        self.scope = scope
        self._context = context
        self.writes = 0
        self.head: str | None = None

    # ---- 共用 ----

    async def _log(self, tool: str, status: str, **data: Any) -> None:
        await self._rt.log("tool", tool=tool, status=status, service=self.scope.service, **data)

    async def _require(self, tool: str) -> None:
        if tool not in self.scope.allowed:
            await self._log(tool, "denied", reason="not_allowed")
            raise ToolDeniedError(f"這個 Agent 沒有 {tool} 工具")

    async def _branch_exists(self) -> bool:
        try:
            await self._git.resolve_ref(self.scope.repo, self.scope.branch)
        except GitNotFoundError:
            return False
        return True

    # ---- repo ----

    async def read_tree(self, ref: str | None = None) -> list[str]:
        await self._require(REPO_READ_TREE)
        target = ref or (self.scope.branch if await self._branch_exists() else "main")
        try:
            entries = await self._git.get_tree(self.scope.repo, target)
        except GitError as exc:
            await self._log(REPO_READ_TREE, "error", ref=target, code=exc.code)
            raise ToolInputError(f"讀不到 {target} 的檔案清單：{exc.message}") from None
        paths = sorted(e.path for e in entries if e.type == "blob")
        await self._log(REPO_READ_TREE, "ok", ref=target, files=len(paths))
        return paths[:MAX_TREE_ENTRIES]

    async def read_file(self, path: str, ref: str | None = None) -> str:
        await self._require(REPO_READ_FILE)
        clean = _normalize_path(path)
        target = ref or (self.scope.branch if await self._branch_exists() else "main")
        try:
            content = await self._git.read_file(self.scope.repo, clean, target)
        except GitNotFoundError:
            await self._log(REPO_READ_FILE, "error", path=clean, ref=target, code="not_found")
            raise ToolInputError(f"{target} 沒有檔案 {clean}") from None
        except (GitError, UnicodeDecodeError) as exc:
            await self._log(REPO_READ_FILE, "error", path=clean, ref=target)
            message = exc.message if isinstance(exc, GitError) else "不是 UTF-8 文字檔"
            raise ToolInputError(f"讀不到 {clean}：{message}") from None
        await self._log(REPO_READ_FILE, "ok", path=clean, ref=target, chars=len(content))
        if len(content) > MAX_READ_CHARS:
            return content[:MAX_READ_CHARS] + "\n…（檔案過長，只回前段）"
        return content

    def _check_writable(self, path: str) -> None:
        if path in self.scope.protected_files:
            raise ToolDeniedError(
                f"{path} 是平台負責的檔案（簽章、Dockerfile、migration 環境、"
                "品質檢查設定或模板測試），不能修改或刪除"
            )
        if not any(
            path.startswith(prefix) if prefix.endswith("/") else path == prefix
            for prefix in self.scope.write_prefixes
        ):
            allowed = "、".join(self.scope.write_prefixes)
            raise ToolDeniedError(f"{path} 不在可寫範圍（{allowed}）")

    def _check_migration(self, path: str, content: str) -> None:
        if f"{self.scope.service}/migrations/versions/" not in path:
            return
        if _SCHEMA_ESCAPE.search(content):
            raise ToolInputError(
                f"{path}：migration 只能在應用自己的 schema 裡建表（由 APP_DB_SCHEMA 決定），"
                "不可以建立／刪除／修改 schema、設定 search_path 或指定 schema="
            )

    async def write_files(
        self,
        files: Mapping[str, str | None],
        message: str,
        *,
        branch: str | None = None,
    ) -> CommitInfo:
        """在 feature branch 做一個 commit（值為 None＝刪除）。

        `branch` 只能是這個服務的 feature branch（省略＝它）；main 或其他分支丟 `ToolDeniedError`。
        """
        await self._require(REPO_WRITE_FILES)
        target = branch or self.scope.branch
        if target != self.scope.branch:
            await self._log(REPO_WRITE_FILES, "denied", branch=target, reason="branch")
            raise ToolDeniedError(
                f"只能寫入這個任務的 feature branch {self.scope.branch}；"
                f"{target} 不允許（main 一律由平台在檢查通過後合併）"
            )
        if not files:
            raise ToolInputError("files 至少要有一個檔案")
        if len(files) > MAX_FILES_PER_WRITE:
            raise ToolInputError(f"一次最多寫 {MAX_FILES_PER_WRITE} 個檔案")
        clean: dict[str, str | None] = {}
        try:
            for raw_path, content in files.items():
                path = _normalize_path(raw_path)
                self._check_writable(path)
                if content is not None:
                    if len(content.encode("utf-8")) > MAX_FILE_BYTES:
                        raise ToolInputError(f"{path} 超過 {MAX_FILE_BYTES // 1000} KB")
                    self._check_migration(path, content)
                clean[path] = content
        except ToolError as exc:
            await self._log(
                REPO_WRITE_FILES,
                "denied" if isinstance(exc, ToolDeniedError) else "invalid",
                branch=target,
                paths=sorted(str(p) for p in files),
                reason=_summary(exc.message),
            )
            raise
        commit_message = (message or "").strip() or f"chore({self.scope.service}): AI 更新"
        try:
            commit = await self._git.commit_files(
                self.scope.repo,
                target,
                clean,
                commit_message[:_COMMIT_MESSAGE_LIMIT],
                base_branch="main",
            )
        except GitError as exc:
            await self._log(REPO_WRITE_FILES, "error", branch=target, code=exc.code)
            raise ToolInputError(f"寫入失敗：{exc.message}") from None
        self.writes += 1
        self.head = commit.sha
        await self._log(
            REPO_WRITE_FILES,
            "ok",
            branch=target,
            commit=commit.sha,
            files={p: (None if c is None else len(c)) for p, c in sorted(clean.items())},
        )
        return commit

    async def commit_template(self, files: Mapping[str, str], message: str) -> CommitInfo:
        """流程用：提交平台模板骨架（`render_service` 的輸出與 manifest）。

        一樣只能寫這個服務的 feature branch；路徑只限服務目錄與根目錄的 manifest
        （不受 Agent 的可寫範圍限制，因為內容是平台模板，不是模型產生的）。
        """
        await self._require(REPO_WRITE_FILES)
        allowed = (f"{self.scope.service}/", MANIFEST_PATH)
        for raw_path in files:
            path = _normalize_path(raw_path)
            if not (path.startswith(allowed[0]) or path == allowed[1]):
                await self._log(REPO_WRITE_FILES, "denied", path=path, source="template")
                raise ToolDeniedError(f"模板檔案 {path} 不在服務目錄內")
        try:
            commit = await self._git.commit_files(
                self.scope.repo, self.scope.branch, dict(files), message, base_branch="main"
            )
        except GitError as exc:
            await self._log(REPO_WRITE_FILES, "error", source="template", code=exc.code)
            raise ToolInputError(f"建立 feature branch 失敗：{exc.message}") from None
        self.head = commit.sha
        await self._log(
            REPO_WRITE_FILES,
            "ok",
            source="template",
            branch=self.scope.branch,
            commit=commit.sha,
            files=len(files),
        )
        return commit

    async def open_pr(self, title: str, body: str) -> PullRequest:
        """feature branch → main。已經有開啟中的 PR 時沿用（重新執行、PR 意見）。"""
        await self._require(REPO_OPEN_PR)
        state = self._context.state(self.scope.service)
        try:
            pull = await self._git.open_pr(
                self.scope.repo, head=self.scope.branch, base="main", title=title, body=body
            )
        except GitConflictError:
            if state.pr_number is None:
                await self._log(REPO_OPEN_PR, "error", code="conflict")
                raise ToolInputError(f"{self.scope.branch} 已有開啟中的 PR，但找不到編號") from None
            await self._log(REPO_OPEN_PR, "ok", pr_number=state.pr_number, reused=True)
            return PullRequest(
                number=state.pr_number,
                title=title,
                head=self.scope.branch,
                base="main",
                head_sha=self.head or "",
                state="open",
                html_url=state.pr_url or "",
            )
        except GitError as exc:
            await self._log(REPO_OPEN_PR, "error", code=exc.code)
            raise ToolInputError(f"開 PR 失敗：{exc.message}") from None
        await self._log(REPO_OPEN_PR, "ok", pr_number=pull.number, head=pull.head)
        return pull

    # ---- sandbox ----

    async def run_checks(self, pr_number: int | None) -> BuildOutcome:
        """觸發建置與品質檢查（feature branch 目前的 head）並等結果。"""
        await self._require(SANDBOX_RUN_CHECKS)
        try:
            commit = await self._git.resolve_ref(self.scope.repo, self.scope.branch)
        except GitError as exc:
            await self._log(SANDBOX_RUN_CHECKS, "error", code=exc.code)
            raise ToolInputError(f"找不到 {self.scope.branch}：{exc.message}") from None
        service = self._context.service(self.scope.service)
        outcome = await self._rt.run_build(
            service, branch=self.scope.branch, commit=commit, pr_number=pr_number
        )
        await self._log(
            SANDBOX_RUN_CHECKS,
            "ok",
            build_id=outcome.build_id,
            attempt=outcome.attempt,
            commit=commit,
            result=outcome.status,
            failed_checks=[c.name for c in outcome.failed_checks],
        )
        return outcome

    async def read_result(self) -> BuildOutcome | None:
        await self._require(SANDBOX_READ_RESULT)
        outcome = await self._rt.latest_build(self.scope.service)
        await self._log(
            SANDBOX_READ_RESULT,
            "ok",
            build_id=None if outcome is None else outcome.build_id,
            result=None if outcome is None else outcome.status,
        )
        return outcome

    # ---- contract／dsl ----

    async def read_contract(self) -> dict[str, Any]:
        await self._require(CONTRACT_READ)
        contract = self._context.contract
        service = self._context.service(self.scope.service)
        data: dict[str, Any] = {
            "contract_version": self._context.contract_version,
            "summary": contract.summary,
            "service": service.model_dump(mode="json"),
            "other_services": [
                {"name": s.name, "kind": s.kind, "purpose": s.purpose}
                for s in contract.services
                if s.name != service.name
            ],
        }
        if service.api_service:
            called = next((s for s in contract.services if s.name == service.api_service), None)
            data["api_service"] = (
                {"name": called.name, "endpoints": [e.model_dump() for e in called.endpoints]}
                if called is not None
                else {
                    "name": service.api_service,
                    "endpoints": "既有服務，請用 repo.read_file 讀它的程式碼",
                }
            )
        await self._log(CONTRACT_READ, "ok")
        return data

    async def read_dsl(self) -> dict[str, Any]:
        await self._require(DSL_READ)
        dsl = self._context.dsl
        await self._log(DSL_READ, "ok", available=dsl is not None)
        return {"available": True, "dsl": dsl} if dsl is not None else {"available": False}

    # ---- 給模型的派送 ----

    async def call_model_tool(self, model_name: str, arguments: Mapping[str, Any]) -> str:
        """執行模型呼叫的工具，回傳給 tool_result 的文字（JSON）；失敗丟 `ToolError`。"""
        name = TOOL_BY_MODEL_NAME.get(model_name)
        if name is None or name in INTERNAL_CODE_TOOLS:
            await self._log(model_name, "denied", reason="unknown_tool")
            raise ToolDeniedError(f"沒有 {model_name} 這個工具")
        if name == REPO_READ_TREE:
            paths = await self.read_tree(_optional_str(arguments, "ref"))
            return json.dumps({"files": paths}, ensure_ascii=False)
        if name == REPO_READ_FILE:
            content = await self.read_file(
                str(arguments.get("path", "")), _optional_str(arguments, "ref")
            )
            return content
        if name == REPO_WRITE_FILES:
            files = _files_argument(arguments.get("files"))
            commit = await self.write_files(
                files,
                str(arguments.get("message") or ""),
                branch=_optional_str(arguments, "branch"),
            )
            return json.dumps(
                {"commit": commit.sha, "branch": commit.branch, "files": sorted(files)},
                ensure_ascii=False,
            )
        if name == SANDBOX_READ_RESULT:
            outcome = await self.read_result()
            return json.dumps(
                {"build": None if outcome is None else outcome.to_dict()}, ensure_ascii=False
            )
        if name == CONTRACT_READ:
            return json.dumps(await self.read_contract(), ensure_ascii=False)
        return json.dumps(await self.read_dsl(), ensure_ascii=False)


def _optional_str(arguments: Mapping[str, Any], key: str) -> str | None:
    value = arguments.get(key)
    return value if isinstance(value, str) and value.strip() else None


def _files_argument(value: object) -> dict[str, str | None]:
    if not isinstance(value, list) or not value:
        raise ToolInputError("files 必須是至少一項的陣列：[{path, content}]")
    files: dict[str, str | None] = {}
    for item in value:
        if not isinstance(item, Mapping):
            raise ToolInputError("files 的每一項必須是 {path, content} 物件")
        path = item.get("path")
        if not isinstance(path, str):
            raise ToolInputError("files[].path 必須是字串")
        if item.get("delete") is True:
            files[path] = None
            continue
        content = item.get("content")
        if not isinstance(content, str):
            raise ToolInputError(f"{path}：content 必須是字串（要刪除檔案請給 delete: true）")
        files[path] = content
    return files


def model_tool_definitions(allowed: Sequence[str]) -> list[ToolDefinition]:
    """交給模型的工具定義（只含 `allowed` 裡、不是流程專用的工具）。"""
    definitions = {
        REPO_READ_TREE: ToolDefinition(
            name=MODEL_TOOL_NAMES[REPO_READ_TREE],
            description=(
                "列出應用 repo 的檔案路徑。ref 省略時是這個服務的 feature branch"
                "（還沒建立時是 main）。"
            ),
            input_schema={
                "type": "object",
                "properties": {"ref": {"type": "string", "description": "分支或 commit"}},
                "additionalProperties": False,
            },
        ),
        REPO_READ_FILE: ToolDefinition(
            name=MODEL_TOOL_NAMES[REPO_READ_FILE],
            description="讀應用 repo 的一個文字檔（repo 根目錄相對路徑）。",
            input_schema={
                "type": "object",
                "properties": {"path": {"type": "string"}, "ref": {"type": "string"}},
                "required": ["path"],
                "additionalProperties": False,
            },
        ),
        REPO_WRITE_FILES: ToolDefinition(
            name=MODEL_TOOL_NAMES[REPO_WRITE_FILES],
            description=(
                "在這個服務的 feature branch 提交一個 commit（新增或覆寫檔案的完整內容；"
                "delete: true 刪除檔案）。只能寫自己的可寫範圍，不能寫 main。"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "files": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": MAX_FILES_PER_WRITE,
                        "items": {
                            "type": "object",
                            "properties": {
                                "path": {"type": "string"},
                                "content": {"type": "string"},
                                "delete": {"type": "boolean"},
                            },
                            "required": ["path"],
                            "additionalProperties": False,
                        },
                    },
                    "message": {
                        "type": "string",
                        "description": "commit 訊息（Conventional Commits）",
                    },
                    "branch": {
                        "type": "string",
                        "description": "省略；只能是這個服務的 feature branch",
                    },
                },
                "required": ["files", "message"],
                "additionalProperties": False,
            },
        ),
        SANDBOX_READ_RESULT: ToolDefinition(
            name=MODEL_TOOL_NAMES[SANDBOX_READ_RESULT],
            description="讀這個服務最近一次建置與品質檢查的結果（失敗項目與重點錯誤）。",
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        ),
        CONTRACT_READ: ToolDefinition(
            name=MODEL_TOOL_NAMES[CONTRACT_READ],
            description=(
                "讀已確認的服務合約：這個服務的端點／頁面／資料表／憑證，與它呼叫的 api 服務。"
            ),
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        ),
        DSL_READ: ToolDefinition(
            name=MODEL_TOOL_NAMES[DSL_READ],
            description="讀已確認的 Application DSL（沒有時 available=false）。",
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        ),
    }
    return [
        definitions[name] for name in CODE_TOOL_NAMES if name in allowed and name in definitions
    ]
