#!/usr/bin/env python3
"""ai-smoke：手動驗證「一句話需求 → 需求文件（→ 應用版本與測試環境部署）」的 AI 流程（#32、#86）。

用法與環境變數見 docs/DEVELOPMENT.md「ai-smoke」一節。這支腳本 **CI 不跑**，只給人手動執行。

兩種模式（輸出格式相同）：

1. 真實模式（預設）：對「已啟動的本機 api＋worker」走一次完整流程，會真的呼叫 Anthropic、花錢。
   登入（SEED_ADMIN_*）→ 建 Project → `POST /ai/generate` → 以一次性 ticket 訂閱任務 SSE 直到結束
   → 把產出文件存到本機並印出路徑、Token 與成本。
   ANTHROPIC_API_KEY 只由 api／worker 程序讀取，這支腳本不讀、不印它；只用
   `GET /ai/providers` 確認伺服器端已設定。

2. `--dry-run`：不連網路、不連資料庫與 Redis、不需要任何金鑰。在本程序內用假 Provider
   （`jb_one_llm.testing.FakeProvider`）與記憶體版 runtime 跑完整的 Requirement Agent 流程，
   驗證參數、檔案輸出與報告格式。需要用 apps/api 的 uv 環境執行（要 import jb_one_agents、jb_one_llm）。

兩個情境（`--scenario`）：

- `requirement`（預設）：到需求文件為止。需求分析完成後任務會停在「確認文件閘門」
  （`waiting_user`＋`waiting_reason=confirm_documents`，#86），這視為正常結束（結束碼 0）。
- `generate-deploy`（#86）：真實模式在閘門後把 `result.documents` 的六份文件逐一
  `POST /specifications/{id}/confirm`、再 `POST /ai/tasks/{id}/continue`，訂閱 SSE 直到父任務
  succeeded 或停在 `confirm_contract`，印出版本號、deployment 狀態與 `/apps/{code}`，再用登入 token 打
  runtime `GET {AI_SMOKE_RUNTIME_URL 或 http://127.0.0.1:8001}/runtime/apps/{code}/manifest?env=test`，
  印出選單與頁面數。`--dry-run` 則在程序內用假 Provider 與 `sample_fragments()` 跑四個 DSL Agent
  （應用架構、資料模型、UI 生成、流程）、組裝並驗證 DSL，不部署。

`--mvp` 把需求換成 MVP 驗收用的「IT 工作需求管理系統」（與 docs/MVP_ACCEPTANCE.md 第 3 步同一段文字）。

環境變數可由使用者 `source .env`、或用 `--env-file` 指向 .env 檔；腳本只取下列鍵，且絕不印出密碼：
`SEED_ADMIN_EMAIL`、`SEED_ADMIN_PASSWORD`、`AI_SMOKE_BASE_URL`、`AI_SMOKE_RUNTIME_URL`、`API_HOST_PORT`。
已存在的環境變數優先於 --env-file。腳本不會把 .env 的內容寫進任何檔案。

結束碼：0 成功；1 任務失敗、被取消或其他執行錯誤；2 參數或設定錯誤；3 逾時，或等待回覆而未回覆。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
import uuid
from collections.abc import Iterator, Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

DEFAULT_REQUEST = "幫我建一套設備管理系統"
# MVP 驗收用的需求（規格書第 11 章「IT 工作需求管理系統」，與 docs/MVP_ACCEPTANCE.md 第 3 步同一段文字）
MVP_REQUEST = (
    "請幫我建一套「IT 工作需求管理系統」。員工可以提出工作需求，填寫需求標題、需求分類、優先級、"
    "需求說明、期望完成日與預估工時。需求要由申請人所屬部門的主管核准；預估工時超過 40 小時的，"
    "核准後還要由資訊部評估。核准後由資訊部指派處理人員，處理人員更新開發進度與測試紀錄，"
    "結案時填寫實際工時。申請人只能看到自己的需求，部門主管只能看到自己部門的需求，"
    "資訊部可以看到全部。主管要有一個 Dashboard，看各狀態件數、各部門件數與本月結案數。"
)
DEFAULT_AUTO_REPLY = "請依常見做法自行決定細節，不需要再詢問；有不確定的地方請列進待釐清問題。"
DEFAULT_TIMEOUT_SECONDS = 900
ALLOWED_ENV_KEYS = (
    "SEED_ADMIN_EMAIL",
    "SEED_ADMIN_PASSWORD",
    "AI_SMOKE_BASE_URL",
    "AI_SMOKE_RUNTIME_URL",
    "API_HOST_PORT",
)
DEFAULT_RUNTIME_URL = "http://127.0.0.1:8001"
SCENARIOS = ("requirement", "generate-deploy")
DOCUMENTS_WAITING_REASON = "confirm_documents"
CONTRACT_WAITING_REASON = "confirm_contract"
TERMINAL_STATUSES = ("succeeded", "failed", "cancelled", "handed_over")
EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_TIMEOUT = 0, 1, 2, 3
_DOCUMENT_ORDER = {
    name: index
    for index, name in enumerate(
        (
            "PRD.md",
            "SRS.md",
            "USER_STORIES.md",
            "ACCEPTANCE_CRITERIA.md",
            "BUSINESS_RULES.md",
            "REQUIREMENTS.json",
        )
    )
}


class SmokeError(Exception):
    """帶結束碼的錯誤；訊息會直接印給使用者（不得含密碼或金鑰）。"""

    def __init__(self, message: str, exit_code: int = EXIT_FAILED) -> None:
        super().__init__(message)
        self.exit_code = exit_code


@dataclass
class SavedDocument:
    filename: str
    version: int
    path: str


@dataclass
class SmokeResult:
    mode: str
    request: str
    status: str
    scenario: str = "requirement"
    task_id: str | None = None
    project_id: str | None = None
    project_name: str | None = None
    conversation_id: str | None = None
    duration_seconds: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_twd: float = 0.0
    events: int = 0
    replies: int = 0
    error: str | None = None
    output_dir: str = ""
    documents: list[SavedDocument] = field(default_factory=list)
    # generate-deploy（#86）
    app_code: str | None = None
    app_version: int | None = None
    app_url: str | None = None
    deployment_status: str | None = None
    manifest_menu_items: int | None = None
    manifest_pages: int | None = None
    dsl_stages: list[str] = field(default_factory=list)


# ---- 參數與環境 ----


def parse_env_file(path: Path) -> dict[str, str]:
    """只讀 `ALLOWED_ENV_KEYS` 的 KEY=VALUE（忽略註解、空行、引號）；其他鍵一律丟掉。"""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SmokeError(f"讀不到 --env-file：{path}（{exc.strerror}）", EXIT_USAGE) from None
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().removeprefix("export ").strip()
        if key not in ALLOWED_ENV_KEYS:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        values[key] = value
    return values


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ai-smoke.py",
        description="一句話需求 → 需求文件的手動冒煙測試（CI 不跑；真實模式會呼叫 Anthropic 並花錢）。",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="用假 Provider 在本程序內跑，不連 API"
    )
    parser.add_argument(
        "--scenario",
        choices=SCENARIOS,
        default="requirement",
        help="requirement（預設）：到需求文件為止，停在確認文件閘門視為正常；"
        "generate-deploy：確認文件、continue、生成應用並部署到測試環境",
    )
    parser.add_argument(
        "--request", default=DEFAULT_REQUEST, help=f"需求內容（預設：{DEFAULT_REQUEST}）"
    )
    parser.add_argument(
        "--mvp",
        action="store_true",
        help="改用 MVP 驗收的需求（IT 工作需求管理系統，docs/MVP_ACCEPTANCE.md 第 3 步）；"
        "不能與 --request 一起用",
    )
    parser.add_argument(
        "--base-url",
        help="api 位址；預設 AI_SMOKE_BASE_URL，再不然 http://127.0.0.1:<API_HOST_PORT 或 8000>",
    )
    parser.add_argument("--env-file", type=Path, help=".env 路徑（只取登入帳密與位址，不印出內容）")
    parser.add_argument(
        "--output-dir", type=Path, help="文件輸出目錄；預設是系統暫存目錄下的新資料夾"
    )
    parser.add_argument(
        "--timeout", type=int, default=DEFAULT_TIMEOUT_SECONDS, help="整體逾時秒數（預設 900）"
    )
    parser.add_argument(
        "--auto-reply", default=DEFAULT_AUTO_REPLY, help="Agent 回問釐清問題時自動回覆的內容"
    )
    parser.add_argument(
        "--max-replies", type=int, default=2, help="最多自動回覆幾次（預設 2；0 = 遇到回問就停止）"
    )
    parser.add_argument(
        "--archive-project", action="store_true", help="結束後封存這次建立的 Project"
    )
    parser.add_argument(
        "--json", action="store_true", help="最後另外印一行 JSON 摘要（給其他腳本讀）"
    )
    return parser


def validate_args(args: argparse.Namespace) -> None:
    if args.mvp:
        if args.request != DEFAULT_REQUEST:
            raise SmokeError("--mvp 與 --request 不能一起用", EXIT_USAGE)
        args.request = MVP_REQUEST
    if not args.request.strip():
        raise SmokeError("--request 不可以是空白", EXIT_USAGE)
    if len(args.request) > 4000:
        raise SmokeError("--request 太長（上限 4000 字）", EXIT_USAGE)
    if args.timeout < 1:
        raise SmokeError("--timeout 必須 >= 1", EXIT_USAGE)
    if args.max_replies < 0:
        raise SmokeError("--max-replies 必須 >= 0", EXIT_USAGE)
    if args.dry_run and (args.base_url or args.env_file):
        print("注意：--dry-run 不連 API，--base-url 與 --env-file 不會用到。", file=sys.stderr)


def resolve_output_dir(path: Path | None) -> Path:
    directory = path if path is not None else Path(tempfile.mkdtemp(prefix="ai-smoke-"))
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / ".write-test"
        probe.write_text("", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        raise SmokeError(f"輸出目錄無法寫入：{directory}（{exc.strerror}）", EXIT_USAGE) from None
    return directory.resolve()


def resolve_settings(args: argparse.Namespace, environ: Mapping[str, str]) -> dict[str, str]:
    """環境變數優先於 --env-file。回傳 base_url、email、password。"""
    merged: dict[str, str] = {}
    if args.env_file is not None:
        merged.update(parse_env_file(args.env_file))
    merged.update({k: environ[k] for k in ALLOWED_ENV_KEYS if environ.get(k)})
    base_url = args.base_url or merged.get("AI_SMOKE_BASE_URL")
    if not base_url:
        base_url = f"http://127.0.0.1:{merged.get('API_HOST_PORT') or '8000'}"
    email = merged.get("SEED_ADMIN_EMAIL", "")
    password = merged.get("SEED_ADMIN_PASSWORD", "")
    missing = [
        name
        for name, value in (("SEED_ADMIN_EMAIL", email), ("SEED_ADMIN_PASSWORD", password))
        if not value
    ]
    if missing:
        raise SmokeError(
            "缺少 "
            + "、".join(missing)
            + "：請先 `source .env`，或加 `--env-file .env`（只取登入帳密）。",
            EXIT_USAGE,
        )
    runtime_url = merged.get("AI_SMOKE_RUNTIME_URL") or DEFAULT_RUNTIME_URL
    return {
        "base_url": base_url.rstrip("/"),
        "runtime_url": runtime_url.rstrip("/"),
        "email": email,
        "password": password,
    }


# ---- 輸出 ----


def short(text: str, limit: int = 70) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def log(message: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {message}", flush=True)


def describe_event(event: Mapping[str, Any]) -> str | None:
    """把一個 SSE 事件轉成一行說明；heartbeat 回傳 None（不印）。"""
    kind = event.get("event_type")
    payload: Mapping[str, Any] = event.get("payload") or {}
    if kind == "task.status":
        scope = payload.get("stage") or "整體任務"
        text = f"狀態 {scope} → {payload.get('status')}"
        if payload.get("queue_position"):
            text += f"（排隊第 {payload['queue_position']} 位）"
        error = payload.get("error") or {}
        if error:
            text += f"：{error.get('message')}"
        return text
    if kind in ("stage.started", "stage.completed", "stage.failed"):
        label = {"stage.started": "開始", "stage.completed": "完成", "stage.failed": "失敗"}[kind]
        return f"階段{label}：{payload.get('name')}（{payload.get('agent_code')}）"
    if kind == "artifact.created":
        artifact = payload.get("artifact") or {}
        return f"產出卡：{artifact.get('title')}（{artifact.get('kind')}）：{short(str(artifact.get('summary', '')))}"
    if kind == "usage.updated":
        return (
            f"用量 {payload.get('step')}：+{payload.get('input_tokens')} 入／+{payload.get('output_tokens')} 出，"
            f"累計 {payload.get('used_tokens')}／{payload.get('budget_tokens')} Token，"
            f"NT${payload.get('total_cost_twd')}"
        )
    if kind == "document.created":
        spec = payload.get("specification") or {}
        return f"文件已產生：{spec.get('filename')} v{spec.get('version')}"
    if kind == "message.created":
        message = payload.get("message") or {}
        return f"訊息（{message.get('role')}）：{short(str(message.get('content', '')))}"
    return None if kind == "heartbeat" else f"事件 {kind}"


def format_report(result: SmokeResult) -> str:
    lines = [
        "",
        "==== ai-smoke 結果 ====",
        f"模式：{'dry-run（假 Provider，未連 API）' if result.mode == 'dry-run' else '真實（對本機 api）'}"
        f"；情境：{result.scenario}",
        f"需求：{result.request}",
        f"結果：{result.status}" + (f"（{result.error}）" if result.error else ""),
    ]
    if result.project_id:
        lines.append(f"Project：{result.project_name}（{result.project_id}）")
    if result.task_id:
        lines.append(f"任務：{result.task_id}")
    lines.append(
        f"耗時：{result.duration_seconds:.1f} 秒；事件／紀錄 {result.events} 筆；自動回覆 {result.replies} 次"
    )
    lines.append(
        f"Token：輸入 {result.input_tokens}／輸出 {result.output_tokens}；成本 NT${result.cost_twd:.4f}"
    )
    lines.append(f"輸出目錄：{result.output_dir}")
    if result.documents:
        lines.append("文件：")
        width = max(len(doc.filename) for doc in result.documents)
        lines.extend(
            f"  {doc.filename:<{width}}  v{doc.version}  {doc.path}" for doc in result.documents
        )
    else:
        lines.append("文件：（沒有）")
    if result.dsl_stages:
        lines.append(f"DSL 片段：{'、'.join(result.dsl_stages)}（已組裝並通過驗證，未部署）")
    if result.app_version is not None:
        lines.append(f"應用版本：v{result.app_version}；部署：{result.deployment_status}")
        lines.append(f"應用：{result.app_code}；測試環境：{result.app_url}")
    if result.manifest_pages is not None:
        lines.append(
            f"Runtime manifest：選單 {result.manifest_menu_items} 項、頁面 {result.manifest_pages} 個"
        )
    return "\n".join(lines)


def save_document(directory: Path, filename: str, version: int, body: str) -> SavedDocument:
    # 檔名只取最後一段，避免伺服器回傳的值帶路徑
    path = directory / Path(filename).name
    path.write_text(body, encoding="utf-8")
    return SavedDocument(filename=Path(filename).name, version=version, path=str(path))


# ---- dry-run：本程序內用假 Provider 跑 Requirement Agent ----


async def run_dry(args: argparse.Namespace, directory: Path) -> SmokeResult:
    try:
        from jb_one_agents.agents import DOCUMENT_FILENAMES, ConversationMessage
        from jb_one_agents.agents.requirement import SUBMIT_TOOL_NAME, run_requirement_agent
        from jb_one_agents.testing import InMemoryAgentRuntime, sample_requirements
        from jb_one_llm.testing import FakeProvider, FakeStep, make_test_gateway
    except ImportError as exc:
        raise SmokeError(
            f"--dry-run 需要 jb_one_agents／jb_one_llm（{exc.name}）；請在 apps/api 用 uv 執行：\n"
            "  cd apps/api && uv run --frozen python ../../scripts/ai-smoke.py --dry-run",
            EXIT_USAGE,
        ) from None

    started = time.monotonic()
    log(f"dry-run：假 Provider、記憶體 runtime；需求「{short(args.request)}」")
    fake = FakeProvider(
        [
            FakeStep.reply(
                "",
                tool_calls=[("toolu_dry_run", SUBMIT_TOOL_NAME, sample_requirements())],
                input_tokens=1200,
                output_tokens=3400,
            ),
            FakeStep.reply(
                "設備管理系統：設備登錄、借用與歸還（dry-run 假摘要）",
                input_tokens=900,
                output_tokens=120,
            ),
        ]
    )
    runtime = InMemoryAgentRuntime(
        make_test_gateway(providers=[fake]),
        messages=[ConversationMessage("user", args.request)],
    )
    result = SmokeResult(
        mode="dry-run",
        request=args.request,
        status="succeeded",
        scenario=args.scenario,
        output_dir=str(directory),
    )
    result.task_id = str(runtime.task_id)
    try:
        agent_result = await run_requirement_agent(runtime)
    except Exception as exc:  # 假 Provider 腳本與流程不一致時，如實回報
        result.status, result.error = "failed", f"{type(exc).__name__}: {exc}"
        result.duration_seconds = time.monotonic() - started
        return result

    for step_name, response in runtime.calls:
        log(
            f"模型呼叫 {step_name}：{response.usage.input_tokens} 入／{response.usage.output_tokens} 出，"
            f"NT${response.cost_twd}"
        )
        result.input_tokens += response.usage.input_tokens
        result.output_tokens += response.usage.output_tokens
        result.cost_twd = round(result.cost_twd + float(response.cost_twd or 0), 4)
    for stored in runtime.documents:
        filename = DOCUMENT_FILENAMES.get(stored.document_type, stored.document_type)
        body = (
            json.dumps(stored.structured, ensure_ascii=False, indent=2)
            if stored.structured is not None
            else (stored.content or "")
        )
        result.documents.append(save_document(directory, filename, stored.version, body))
        log(f"文件已產生：{filename} v{stored.version}")
    result.events = len(runtime.logs)
    log(f"Agent：{agent_result.summary}")
    if args.scenario == "generate-deploy":
        try:
            await _dry_run_generation(result, runtime.documents)
        except SmokeError:
            raise
        except Exception as exc:  # 假 Provider 腳本與流程不一致時，如實回報
            result.status, result.error = "failed", f"{type(exc).__name__}: {exc}"
    result.duration_seconds = time.monotonic() - started
    return result


async def _dry_run_generation(result: SmokeResult, stored_documents: Any) -> None:
    """四個 DSL Agent（假 Provider＋`sample_fragments()`）→ 組裝 → 驗證；不部署（#86）。"""
    try:
        import jb_one_dsl
        from jb_one_agents.agents import (
            run_app_skeleton_agent,
            run_data_model_agent,
            run_ui_agent,
            run_workflow_agent,
        )
        from jb_one_agents.agents.architect.dsl import SUBMIT_APP_SKELETON_TOOL_NAME
        from jb_one_agents.agents.base import ContextDocument, GenerationInputs
        from jb_one_agents.agents.database.dsl import SUBMIT_DATA_MODEL_TOOL_NAME
        from jb_one_agents.agents.generation.fragments import assemble_dsl
        from jb_one_agents.agents.ui import SUBMIT_PAGES_TOOL_NAME
        from jb_one_agents.agents.workflow import SUBMIT_APPROVALS_TOOL_NAME
        from jb_one_agents.testing import InMemoryAgentRuntime, sample_fragments
        from jb_one_llm.testing import FakeProvider, FakeStep, make_test_gateway
    except ImportError as exc:
        raise SmokeError(
            f"--scenario generate-deploy 的 dry-run 需要生成 Agent 模組（{exc.name}）；"
            "請在 apps/api 用 uv 執行，且程式碼要包含 #86。",
            EXIT_USAGE,
        ) from None

    app_code = "smoke_app"
    sample = sample_fragments(app_code)
    stages = (
        ("app_skeleton", "應用架構", SUBMIT_APP_SKELETON_TOOL_NAME, run_app_skeleton_agent),
        ("data_model", "資料模型", SUBMIT_DATA_MODEL_TOOL_NAME, run_data_model_agent),
        ("ui", "UI 生成", SUBMIT_PAGES_TOOL_NAME, run_ui_agent),
        ("workflow", "流程", SUBMIT_APPROVALS_TOOL_NAME, run_workflow_agent),
    )
    # 需求分析的產出視為「已確認」的文件（真實流程由 Owner 確認；dry-run 不經過資料庫）
    documents = tuple(
        ContextDocument(
            id=uuid.uuid4(),
            document_type=doc.document_type,
            version=doc.version,
            status="confirmed",
            content=doc.content,
            structured=doc.structured,
        )
        for doc in stored_documents
    )
    structured = next((doc.structured for doc in documents if doc.structured), None)
    fragments: dict[str, dict[str, Any]] = {}
    for stage, label, tool_name, run in stages:
        fake = FakeProvider(
            [
                FakeStep.reply(
                    "",
                    tool_calls=[(f"toolu_{stage}", tool_name, sample[stage])],
                    input_tokens=2000,
                    output_tokens=3000,
                )
            ]
        )
        runtime = InMemoryAgentRuntime(
            make_test_gateway(providers=[fake]),
            generation_inputs=GenerationInputs(
                app_code=app_code,
                app_name="Smoke 應用",
                project_summary=None,
                documents=tuple(d for d in documents if d.structured is None),
                structured=structured,
                fragments=dict(fragments),
                previous_dsl=None,
                previous_version=None,
            ),
        )
        log(f"dry-run：{label}（{stage}）")
        agent_result = await run(runtime)
        fragments[stage] = agent_result.data["dsl_fragment"]
        artifact = agent_result.data["artifact"]
        log(f"產出卡：{artifact['title']}：{short(artifact['summary'])}")
        result.dsl_stages.append(stage)
        for _, response in runtime.calls:
            result.input_tokens += response.usage.input_tokens
            result.output_tokens += response.usage.output_tokens
            result.cost_twd = round(result.cost_twd + float(response.cost_twd or 0), 4)
    dsl = assemble_dsl(fragments, app_code=app_code, previous_dsl=None)
    validation = jb_one_dsl.validate(dsl)
    if validation.issues:
        details = "；".join(f"{i.path}：{i.message}" for i in validation.issues[:3])
        raise SmokeError(f"組裝後的 DSL 沒有通過驗證：{details}")
    log(
        f"DSL 組裝並驗證通過：{len(dsl.get('pages', []))} 個頁面、{len(dsl.get('entities', []))} 個實體"
    )


# ---- 真實模式：對本機 api 走完整流程 ----


def sse_events(response: Any) -> Iterator[dict[str, Any]]:
    """把 `text/event-stream` 解析成事件（只取 data 的 JSON；heartbeat 也會產出）。"""
    event_name = ""
    data_lines: list[str] = []
    for line in response.iter_lines():
        if line == "":
            if data_lines:
                try:
                    event = json.loads("\n".join(data_lines))
                except json.JSONDecodeError:
                    event = {}
                event.setdefault("event_type", event_name or "message")
                yield event
            event_name, data_lines = "", []
        elif line.startswith("event:"):
            event_name = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].lstrip())


def api_data(response: Any, action: str) -> Any:
    """取統一回應格式的 data；失敗時丟出帶 code／message 的 SmokeError（不含請求內容）。"""
    try:
        body = response.json()
    except ValueError:
        body = {}
    if response.status_code >= 400 or not body.get("success", False):
        error = body.get("error") or {}
        raise SmokeError(
            f"{action}失敗：HTTP {response.status_code} {error.get('code', '')} {error.get('message', '')}".strip()
        )
    return body.get("data")


def run_live(args: argparse.Namespace, directory: Path, settings: Mapping[str, str]) -> SmokeResult:
    try:
        import httpx
    except ImportError:
        raise SmokeError(
            "真實模式需要 httpx；請在 apps/api 用 uv 執行：\n"
            "  cd apps/api && uv run --frozen python ../../scripts/ai-smoke.py",
            EXIT_USAGE,
        ) from None

    started = time.monotonic()
    deadline = started + float(args.timeout)
    base = settings["base_url"]
    result = SmokeResult(
        mode="live",
        request=args.request,
        status="running",
        scenario=args.scenario,
        output_dir=str(directory),
    )
    timeout = httpx.Timeout(30.0, read=60.0)

    def remaining() -> float:
        left = deadline - time.monotonic()
        if left <= 0:
            raise SmokeError(f"超過 --timeout（{args.timeout} 秒）", EXIT_TIMEOUT)
        return left

    try:
        client = httpx.Client(base_url=base, timeout=timeout)
    except Exception as exc:  # 網址格式錯誤等
        raise SmokeError(f"無法建立連線：{type(exc).__name__}", EXIT_USAGE) from None
    with client:
        log(f"登入 {base}（{settings['email']}）")
        try:
            login = client.post(
                "/api/v1/auth/login",
                json={"identifier": settings["email"], "password": settings["password"]},
            )
        except httpx.HTTPError as exc:
            raise SmokeError(
                f"連不上 {base}（{type(exc).__name__}）；api 與 worker 啟動了嗎？見 README「Phase 2 啟動與驗證」。",
                EXIT_USAGE,
            ) from None
        token = api_data(login, "登入")["access_token"]
        client.headers["Authorization"] = f"Bearer {token}"

        providers = client.get("/api/v1/ai/providers")
        if providers.status_code == 200:
            anthropic = next(
                (p for p in providers.json()["data"] if p["name"] == "anthropic"), None
            )
            if anthropic is not None and not anthropic["configured"]:
                raise SmokeError(
                    "伺服器端的 ANTHROPIC_API_KEY 沒設定（api 與 worker 都要有）；設定後重啟 api、worker。",
                    EXIT_USAGE,
                )
        elif providers.status_code != 403:
            api_data(providers, "查詢 Provider 狀態")

        name = f"AI Smoke {datetime.now():%Y-%m-%d %H:%M:%S}"
        project = api_data(
            client.post(
                "/api/v1/projects", json={"name": name, "description": "ai-smoke 自動建立"}
            ),
            "建立 Project",
        )
        result.project_id, result.project_name = project["id"], project["name"]
        log(f"已建立 Project：{name}")

        generated = api_data(
            client.post(
                "/api/v1/ai/generate", json={"project_id": project["id"], "request": args.request}
            ),
            "送出需求",
        )
        task_id = result.task_id = generated["task_id"]
        result.conversation_id = generated["conversation_id"]
        log(f"任務 {task_id} 已受理，預計 {generated['estimated_steps']} 個步驟")

        waiting_replies = 0
        continued = False
        try:
            while result.status == "running":
                remaining()
                ticket = api_data(
                    client.post("/api/v1/ai/events/ticket", json={"project_id": project["id"]}),
                    "取得 SSE ticket",
                )["ticket"]
                with client.stream(
                    "GET", f"/api/v1/ai/tasks/{task_id}/events", params={"ticket": ticket}
                ) as stream:
                    if stream.status_code != 200:
                        stream.read()
                        api_data(stream, "訂閱 SSE")
                    for event in sse_events(stream):
                        remaining()
                        line = describe_event(event)
                        if line is not None:
                            result.events += 1
                            log(line)
                        payload = event.get("payload") or {}
                        if event.get("event_type") != "task.status":
                            continue
                        if (
                            payload.get("status") == "waiting_user"
                            and payload.get("waiting_reason") == DOCUMENTS_WAITING_REASON
                            and payload.get("task_id") == task_id
                        ):
                            if args.scenario == "requirement":
                                # 確認文件閘門（#86）：需求情境到此為止，視為正常結束
                                result.status = "waiting_documents"
                                log("需求文件已產出，停在確認文件閘門（需求情境到此結束）")
                                break
                            if not continued:
                                continued = True
                                confirm_and_continue(client, task_id, log)
                            continue
                        if (
                            payload.get("status") == "waiting_user"
                            and payload.get("waiting_reason") == CONTRACT_WAITING_REASON
                        ):
                            # 架構設計產出有服務的合約（#52）：等 Owner 確認，煙霧測試到此為止
                            result.status = "waiting_contract"
                            log("架構設計產出服務合約，等待 Project Owner 確認（不自動確認）")
                            break
                        if payload.get("status") == "waiting_user" and payload.get("questions"):
                            if waiting_replies >= args.max_replies:
                                result.status = "waiting_user"
                                result.error = "Agent 回問釐清問題，已達 --max-replies，沒有回覆"
                                for question in payload["questions"]:
                                    log(f"  問題：{short(str(question), 100)}")
                                raise SmokeError(result.error, EXIT_TIMEOUT)
                            waiting_replies += 1
                            result.replies = waiting_replies
                            log(f"自動回覆第 {waiting_replies} 次：{short(args.auto_reply)}")
                            api_data(
                                client.post(
                                    f"/api/v1/conversations/{result.conversation_id}/messages",
                                    json={
                                        "content": args.auto_reply,
                                        "reply_to_task_id": task_id,
                                    },
                                ),
                                "回覆釐清問題",
                            )
                        elif (
                            payload.get("task_id") == task_id
                            and payload.get("status") in TERMINAL_STATUSES
                        ):
                            result.status = payload["status"]
                    # 串流正常結束但還沒看到終止事件（例如連線被中斷）：查任務現況再決定要不要重連
                    if result.status == "running":
                        current = api_data(client.get(f"/api/v1/ai/tasks/{task_id}"), "查詢任務")
                        if current["status"] in TERMINAL_STATUSES:
                            result.status = current["status"]
                        else:
                            time.sleep(min(2.0, remaining()))
        except httpx.HTTPError as exc:
            raise SmokeError(f"SSE 連線中斷（{type(exc).__name__}）", EXIT_FAILED) from None

        final = api_data(client.get(f"/api/v1/ai/tasks/{task_id}"), "查詢任務")
        result.input_tokens = final["usage"]["input_tokens"]
        result.output_tokens = final["usage"]["output_tokens"]
        result.cost_twd = float(final["usage"]["cost_twd"])
        if final.get("error"):
            result.error = f"{final['error'].get('code')}：{final['error'].get('message')}"

        specs = api_data(
            client.get(
                f"/api/v1/projects/{project['id']}/specifications",
                params={"conversation_id": result.conversation_id},
            ),
            "列出文件",
        )
        for spec in specs:
            detail = api_data(client.get(f"/api/v1/specifications/{spec['id']}"), "讀取文件")
            # 服務合約（#52）content 與 structured 都有：存 Markdown 說明
            body = (
                detail["content"]
                if detail.get("content")
                else json.dumps(detail.get("structured"), ensure_ascii=False, indent=2)
            )
            result.documents.append(
                save_document(directory, spec["filename"], spec["version"], body)
            )

        if args.scenario == "generate-deploy":
            report_deployment(client, final, result, settings)

        if args.archive_project:
            client.delete(f"/api/v1/projects/{project['id']}")
            log("已封存這次建立的 Project")

    result.documents.sort(key=lambda doc: _DOCUMENT_ORDER.get(doc.filename, len(_DOCUMENT_ORDER)))
    result.duration_seconds = time.monotonic() - started
    return result


def confirm_and_continue(client: Any, task_id: str, say: Any) -> None:
    """確認閘門任務 `result.documents` 的文件（已確認的略過），再 `POST /ai/tasks/{id}/continue`。"""
    task = api_data(client.get(f"/api/v1/ai/tasks/{task_id}"), "查詢任務")
    documents = (task.get("result") or {}).get("documents") or []
    for document in documents:
        detail = api_data(client.get(f"/api/v1/specifications/{document['id']}"), "讀取文件")
        if detail.get("status") == "confirmed":
            continue
        api_data(client.post(f"/api/v1/specifications/{document['id']}/confirm"), "確認文件")
        say(f"已確認文件：{document.get('document_type')} v{document.get('version')}")
    api_data(client.post(f"/api/v1/ai/tasks/{task_id}/continue"), "開始生成應用")
    say(f"已按「開始生成應用」（需求文件 v{(task.get('result') or {}).get('documents_version')}）")


def report_deployment(
    client: Any, final: Mapping[str, Any], result: SmokeResult, settings: Mapping[str, str]
) -> None:
    """generate-deploy：印版本號、deployment 狀態、`/apps/{code}`，並讀 runtime manifest（#86）。"""
    release = next(
        (c for c in final.get("children") or [] if c.get("stage") == "app_release"), None
    )
    info = (release or {}).get("result") or {}
    if not info.get("app_version_id"):
        log("沒有產生應用版本（任務未走到「產生版本與測試部署」階段）")
        return
    result.app_code, result.app_version = info.get("app_code"), info.get("app_version")
    result.app_url = info.get("app_url")
    deployment = api_data(client.get(f"/api/v1/deployments/{info['deployment_id']}"), "查詢部署")
    result.deployment_status = deployment["status"]
    log(f"應用版本 v{result.app_version}；部署 {result.deployment_status}；{result.app_url}")
    manifest_url = f"{settings['runtime_url']}/runtime/apps/{result.app_code}/manifest"
    try:
        response = client.get(
            manifest_url, params={"env": "test"}, headers={"Accept": "application/json"}
        )
        body = response.json()
    except Exception as exc:  # runtime 沒啟動等
        log(f"讀不到 runtime manifest（{type(exc).__name__}）：{manifest_url}")
        return
    manifest = body.get("data", body) if isinstance(body, dict) else {}
    if response.status_code != 200 or not isinstance(manifest, dict):
        log(f"runtime manifest 回應 HTTP {response.status_code}")
        return
    result.manifest_menu_items = len(manifest.get("menu") or [])
    result.manifest_pages = len(manifest.get("pages") or [])
    log(f"manifest：選單 {result.manifest_menu_items} 項、頁面 {result.manifest_pages} 個")


# ---- 進入點 ----


def exit_code_for(result: SmokeResult) -> int:
    # 需求文件五份以上；架構設計停在「等待確認合約」（#52）、需求情境停在「確認文件閘門」（#86）
    # 也算正常完成。generate-deploy 還要有部署成功的應用版本（dry-run 則是四個 DSL 階段都通過）。
    if result.status in ("succeeded", "waiting_contract", "waiting_documents") and (
        len(result.documents) >= 5
    ):
        if result.scenario != "generate-deploy":
            return EXIT_OK
        if result.mode == "dry-run":
            return EXIT_OK if len(result.dsl_stages) == 4 else EXIT_FAILED
        return EXIT_OK if result.deployment_status == "succeeded" else EXIT_FAILED
    return EXIT_TIMEOUT if result.status == "waiting_user" else EXIT_FAILED


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    environ = os.environ if environ is None else environ
    result: SmokeResult | None = None
    try:
        validate_args(args)
        directory = resolve_output_dir(args.output_dir)
        if args.dry_run:
            result = asyncio.run(run_dry(args, directory))
        else:
            result = run_live(args, directory, resolve_settings(args, environ))
    except SmokeError as exc:
        print(f"錯誤：{exc}", file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        print("已中止。", file=sys.stderr)
        return EXIT_FAILED

    print(format_report(result))
    if args.json:
        print(json.dumps(asdict(result), ensure_ascii=False))
    return exit_code_for(result)


if __name__ == "__main__":
    sys.exit(main())
