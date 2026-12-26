"""程式碼階段的工作區：feature branch 的模板骨架、manifest 合併、PR 標題與描述（#53）。

每個服務一個 feature branch（`ai/<父任務 id>/<服務>`）、一個 PR：

1. 第一次處理這個服務時，從 main 開出分支並提交模板骨架（`render_service`，新服務才渲染；
   修改既有服務直接在現有程式碼上改）與合併後的 `jb-one.manifest.json`。
2. Agent 在分支上逐次 commit（A05 migration → A06／A07 程式碼）。
3. A06／A07 開 PR，描述含這個服務的合約摘要。

manifest：main 上既有的服務＋合約裡的服務（同名以合約為準），每個分支都寫同一份完整清單，
所以多個 PR 依序合併時不會因為 manifest 衝突（內容相同）。
"""

from __future__ import annotations

import json
from typing import Any

from jb_one_agents.agents.architect.contract.schema import ContractService
from jb_one_agents.agents.code.ports import CodeContext
from jb_one_agents.tools.code import CodeTools
from jb_one_codegen import (
    MANIFEST_FILENAME,
    manifest_entry,
    render_manifest,
    render_service,
    validate_manifest,
)
from jb_one_git import GitClient, GitError, GitNotFoundError

_KIND = {"api": "API 服務", "page": "自訂頁面"}
_CHANGE = {"new": "新增", "existing": "修改既有"}


async def _main_manifest_entries(git: GitClient, repo: str) -> list[dict[str, Any]]:
    try:
        text = await git.read_file(repo, MANIFEST_FILENAME, "main")
    except GitNotFoundError:
        return []
    try:
        data = json.loads(text)
    except ValueError:
        return []
    if validate_manifest(data):
        return []
    return [dict(entry) for entry in data.get("services", [])]


async def merged_manifest(git: GitClient, context: CodeContext) -> str:
    """main 的 manifest＋合約的全部服務（同名以合約為準）。"""
    entries = {e["name"]: e for e in await _main_manifest_entries(git, context.repo)}
    for service in context.contract.services:
        entries[service.name] = manifest_entry(
            service.kind, service.name, service.codegen_contract()
        )
    return render_manifest(list(entries.values()))


async def branch_exists(git: GitClient, repo: str, branch: str) -> bool:
    try:
        await git.resolve_ref(repo, branch)
    except GitNotFoundError:
        return False
    return True


async def branch_head(git: GitClient, repo: str, branch: str) -> str | None:
    try:
        return await git.resolve_ref(repo, branch)
    except GitNotFoundError:
        return None


async def prepare_branch(
    tools: CodeTools, git: GitClient, context: CodeContext, service: ContractService
) -> bool:
    """分支不存在時提交模板骨架與 manifest；回傳這次是否建立了分支。"""
    repo, branch = context.repo, tools.scope.branch
    if await branch_exists(git, repo, branch):
        return False
    try:
        main_paths = {e.path for e in await git.get_tree(repo, "main") if e.type == "blob"}
    except GitError:
        main_paths = set()
    files: dict[str, str] = {}
    if not any(path.startswith(f"{service.name}/") for path in main_paths):
        files.update(render_service(service.kind, service.name, service.codegen_contract()))
    manifest = await merged_manifest(git, context)
    try:
        current = await git.read_file(repo, MANIFEST_FILENAME, "main")
    except GitNotFoundError:
        current = None
    if manifest != current:
        files[MANIFEST_FILENAME] = manifest
    if not files:
        # 既有服務、manifest 也不用改：等 Agent 第一次寫入時才從 main 開出分支
        return False
    await tools.commit_template(
        files, f"chore({service.name}): 由平台模板建立服務骨架與 manifest（AI 任務）"
    )
    return True


def service_summary(service: ContractService) -> str:
    """一個服務的合約摘要（Markdown，PR 描述與給 Agent 的指令共用）。"""
    lines = [
        f"- 種類：{_KIND[service.kind]}（{service.kind}）・{_CHANGE[service.change]}",
        f"- 用途：{service.purpose}",
        f"- 為什麼 Application DSL 做不到：{service.rationale}",
    ]
    if service.title:
        lines.insert(0, f"- 標題：{service.title}")
    if service.requirement_refs:
        lines.append(f"- 對應需求：{'、'.join(service.requirement_refs)}")
    if service.api_service:
        lines.append(f"- 呼叫的 api 服務：`{service.api_service}`")
    if service.endpoints:
        lines += ["", "| Method | Path | 說明 |", "|---|---|---|"]
        lines += [f"| {e.method} | `{e.path}` | {e.summary} |" for e in service.endpoints]
    if service.routes:
        lines += ["", "頁面："]
        lines += [f"- `{r.path}`：{r.title}" for r in service.routes]
    if service.tables:
        lines += ["", "資料表（只在應用自己的 schema）："]
        lines += [f"- `{t.name}`：{t.purpose}" for t in service.tables]
    if service.required_secrets:
        lines += [
            "",
            "需要的憑證（部署時由平台注入）："
            + "、".join(f"`{s}`" for s in service.required_secrets),
        ]
    return "\n".join(lines)


def pr_title(service: ContractService) -> str:
    title = service.title or service.purpose
    if len(title) > 60:
        title = title[:60] + "…"
    return f"feat({service.name}): {title}"


def pr_body(service: ContractService, context: CodeContext) -> str:
    return "\n".join(
        [
            f"由 jb-one AI 依**服務合約 v{context.contract_version}** 產生"
            f"（AI 任務 `{context.task_ref}`）。",
            "",
            "建置與品質檢查（Ruff／mypy／pytest 或 ESLint／tsc／vitest、秘密掃描、"
            "Dockerfile 非 root）全部通過後才會由平台合併；請不要直接合併。"
            "要調整請在平台的程式碼服務頁對這個 PR 留意見。",
            "",
            f"## 合約摘要：`{service.name}`",
            "",
            service_summary(service),
            "",
            "## 整體說明",
            "",
            context.contract.summary.strip(),
        ]
    )
