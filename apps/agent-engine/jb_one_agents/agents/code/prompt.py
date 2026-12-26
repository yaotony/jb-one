"""程式碼階段共用的 prompt 片段與指令組裝（#53）。各 Agent 的 system prompt 在自己的模組。"""

from __future__ import annotations

import json

from jb_one_agents.agents.architect.contract.schema import ContractService
from jb_one_agents.agents.code.ports import BuildOutcome, CodeContext, Revision
from jb_one_agents.agents.code.workspace import service_summary

COMMON_RULES = """\
## 平台規則（一定要遵守）
- 你只能透過工具工作：repo_read_tree／repo_read_file 讀程式碼，repo_write_files 寫進這個服務的
  feature branch（寫 main 或別的分支、寫可寫範圍以外的路徑都會被拒絕）。你沒有 shell、資料庫或網路。
- 服務的形狀固定：一個服務＝應用 repo 的一個子目錄＝一個 container。平台負責的檔案**寫不進去**
  （工具會拒絕）：Dockerfile、jb-one.manifest.json、簽章與驗章（api：service/main.py、settings.py、
  signature.py、auth.py；page：proxy.ts、lib/signature.ts、lib/config.ts、lib/identity.ts、
  lib/api-client.ts）、migration 環境（migrations/env.py、alembic.ini）、品質檢查設定
  （pyproject.toml、package.json、tsconfig.json、eslint.config.mjs、vitest.config.ts）與模板測試。
- 服務只信任平台簽的身分 header，自己不做登入。
- 程式碼、測試、設定檔裡都不可以寫任何秘密（API key、密碼、連線字串）；憑證一律從環境變數讀
  （合約的 required_secrets 已經在 Settings 裡）。秘密掃描會擋。
- 測試只能用合成資料（tests/synthetic_data.py 自己產生），不可以假設有任何正式資料。
- 只能用 base image 離線快取裡的套件（api：fastapi、sqlalchemy、alembic、httpx、openpyxl、
  python-dateutil 等模板相依；page：模板 package.json 的相依），不要新增其他相依。
- 寫檔一律給完整內容（不是 diff）；commit 訊息用 Conventional Commits、繁體中文。
- 做完呼叫 submit_work，附上這次改了什麼的摘要。
"""


def files_block(paths: list[str], service: str, limit: int = 200) -> str:
    own = [p for p in paths if p.startswith(f"{service}/")]
    shown = own[:limit]
    more = "" if len(own) <= limit else f"\n…另外 {len(own) - limit} 個檔案"
    return "\n".join(f"- {p}" for p in shown) + more if shown else "（服務目錄還沒有檔案）"


def implement_instruction(
    service: ContractService, context: CodeContext, paths: list[str], *, goal: str
) -> str:
    start = (
        "feature branch 已由平台從模板建立。"
        if service.change == "new"
        else "這是既有服務：feature branch 從 main 開出，請在現有程式碼上修改。"
    )
    return "\n\n".join(
        [
            f"# 任務：{goal}",
            f"服務 `{service.name}`（{service.kind}）。{start}",
            f"## 合約摘要（服務合約 v{context.contract_version}）\n{service_summary(service)}",
            f"## 服務目錄目前的檔案\n{files_block(paths, service.name)}",
            "需要更多資訊時用 contract_read（完整合約）、dsl_read（Application DSL）、"
            "repo_read_file（讀現有程式碼）。",
        ]
    )


def migration_instruction(service: ContractService, context: CodeContext, paths: list[str]) -> str:
    tables = json.dumps([t.model_dump() for t in service.tables], ensure_ascii=False, indent=1)
    existing = sorted(
        p
        for p in paths
        if p.startswith(f"{service.name}/migrations/versions/") and p.endswith(".py")
    )
    history = (
        "這個服務已經有 migration："
        + "、".join(f"`{p}`" for p in existing)
        + "。請先讀它們，只為**還沒建立**的資料表或欄位寫新的 migration（`down_revision` 接最新一個）；"
        "合約的資料表都已存在時不必寫檔，直接呼叫 submit_work 說明。"
        if existing
        else "這個服務還沒有 migration：第一個 migration 的 `down_revision = None`。"
    )
    return "\n\n".join(
        [
            f"# 任務：為服務 `{service.name}` 撰寫 Alembic migration",
            f"合約宣告的資料表：\n```json\n{tables}\n```",
            history,
            f"## 合約摘要（服務合約 v{context.contract_version}）\n{service_summary(service)}",
            f"## 服務目錄目前的檔案\n{files_block(paths, service.name)}",
            f"只能寫 `{service.name}/migrations/versions/` 底下的 migration 檔與 "
            f"`{service.name}/tests/synthetic_data.py`（建立測試用的合成資料）。",
        ]
    )


def fix_instruction(outcome: BuildOutcome, round_no: int, max_rounds: int) -> str:
    """檢查失敗 → 修正指令：失敗項目與重點錯誤（呼叫端送出前一律先遮罩）。"""
    lines = [
        f"# 自動修正第 {round_no}／{max_rounds} 輪",
        f"服務 `{outcome.service}` 第 {outcome.attempt} 次建置與品質檢查沒有通過"
        f"（commit {outcome.commit[:12]}）。",
    ]
    if outcome.error_message:
        lines.append(f"建置結果：{outcome.error_message}")
    failed = outcome.failed_checks
    if failed:
        lines.append("## 失敗的檢查項目")
        for check in failed:
            lines.append(f"### {check.name}：{check.summary}")
            if check.details:
                lines.append("```\n" + "\n".join(check.details[:40]) + "\n```")
    lines.append(
        "請讀相關檔案找出原因，用 repo_write_files 修正（只修造成失敗的地方，不要重寫整個服務），"
        "然後呼叫 submit_work。修正後平台會自動重跑全部檢查。"
    )
    return "\n\n".join(lines)


def revision_instruction(service: ContractService, revisions: list[Revision]) -> str:
    lines = [
        f"# Owner 對服務 `{service.name}` 的 PR 留了修改意見",
        "請依意見修改 feature branch 上的程式碼（合約不變；意見和合約衝突時以合約為準，"
        "並在 submit_work 的摘要說明）。",
        "## 意見",
    ]
    for index, revision in enumerate(revisions, start=1):
        author = f"（{revision.author}）" if revision.author else ""
        lines.append(f"{index}. {revision.body.strip()}{author}")
    lines.append(f"## 合約摘要\n{service_summary(service)}")
    return "\n\n".join(lines)
