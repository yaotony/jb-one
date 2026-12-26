#!/usr/bin/env python3
"""phase6-smoke：手動驗證 Phase 6 的兩段端到端情境（issue #65）。**CI 不跑**，只給人手動執行。

為什麼另外寫、不延伸 `ai-smoke.py`：ai-smoke 的重點是「一句話需求 → 需求文件」與 `--dry-run`
（假 Provider、不連網路）；這兩段情境一定要連真服務（n8n、SMTP、Voyage、Anthropic），沒有 dry-run，
前置條件也完全不同，混在一起會讓 ai-smoke 的選項與結束碼變得難懂。兩支腳本互相獨立。

兩個子指令：

  notify     文件確認 → outbox 事件 → n8n 收到並執行流程 → Project Owner 收到通知
             需要：真 n8n（且 `N8N_API_KEY` 已設定）、event-dispatcher 在跑、SMTP 外部連線；
             要避免打擾真人，伺服器端請設 `NOTIFICATIONS_REDIRECT_TO`。
  knowledge  上傳一份知識文件 → 切段與 embedding → 檢索 → 需求分析引用這份文件
             需要：api 與 worker 都有 embedding 供應商的 key（依 `AI_EMBEDDING_PROVIDER`：
             `VOYAGE_API_KEY` 或 `OPENAI_API_KEY`）與 `ANTHROPIC_API_KEY`（會花錢，金額很小）。
             需求分析完成後任務停在確認文件閘門（#86），腳本到此判定，不繼續生成應用。

腳本**只讀環境變數**（不讀 `.env` 檔、不印出密碼與任何金鑰；伺服器端的 key 腳本碰不到）：

  SEED_ADMIN_EMAIL、SEED_ADMIN_PASSWORD   登入用（System Admin；要有 automation.manage、
                                           knowledge.manage）
  PHASE6_SMOKE_BASE_URL                    api 位址；沒設就依序看 AI_SMOKE_BASE_URL、
                                           `http://127.0.0.1:${API_HOST_PORT:-8000}`

執行前自己載入環境變數，例如：`set -a; source ../../.env; set +a`。

用法與前置條件的完整說明見 docs/DEVELOPMENT.md「phase6-smoke」一節。

結束碼：0 通過；1 失敗（流程或文件處理失敗、沒有引用）；2 參數或設定錯誤、前置條件不足；
3 逾時（沒有在時限內看到結果，不代表一定失敗）。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Mapping
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_TIMEOUT = 0, 1, 2, 3
TERMINAL_TASK_STATUSES = ("succeeded", "failed", "cancelled", "handed_over")
# 需求分析完成後父任務停在確認文件閘門（`waiting_user`＋`result.waiting_reason`，#86）；
# knowledge 情境只驗證需求分析的引用，到這裡就算完成，不按「開始生成應用」
DOCUMENTS_WAITING_REASON = "confirm_documents"
REPO_ROOT = Path(__file__).resolve().parent.parent
DEMO_FLOW_FILE = (
    REPO_ROOT / "integrations" / "n8n" / "workflows" / "jb-one-spec-confirmed-notify.json"
)
DEMO_FLOW_NAME = "文件確認通知 Project Owner（示範）"
SMTP_PLACEHOLDER = "__JB_ONE_SMTP_CONNECTION_ID__"
EVENT_TYPE = "specification.confirmed"

SAMPLE_TITLE = "Phase6 Smoke 差旅費用管理規定（範例）"
SAMPLE_FILENAME = "phase6-smoke-travel-policy.md"
SAMPLE_DOCUMENT = """# 差旅費用管理規定（Phase 6 smoke 範例）

本文件只用來驗證知識庫，不是真實的公司規定，不含任何個資。

## 第一條 住宿
國內出差住宿每晚上限新台幣 3,200 元；台北市與高雄市區上限新台幣 3,800 元。超過上限須在出發前
由部門主管簽核。

## 第二條 交通
高鐵限搭標準車廂。計程車僅限沒有大眾運輸可用的路段，並須附收據。

## 第三條 膳雜費
國內出差每日膳雜費新台幣 500 元，免附收據。

## 第四條 核銷期限
返回後 7 個工作日內提出核銷並附上收據；逾期須由部門主管書面說明原因。

## 第五條 簽核門檻
單次差旅費用新台幣 10,000 元以下由部門主管簽核；超過 10,000 元由副總經理簽核。
"""
DEFAULT_QUERY = "出差住宿費用上限是多少"
DEFAULT_REQUEST = (
    "幫我建一套差旅申請與核銷系統。住宿與交通費用上限、核銷期限與簽核門檻，"
    "請依公司的差旅費用管理規定。"
)
DEFAULT_AUTO_REPLY = (
    "請依公司差旅費用管理規定與常見做法自行決定細節，不需要再詢問；不確定的地方請列進待釐清問題。"
)


class SmokeError(Exception):
    """帶結束碼的錯誤；訊息會直接印給使用者（不得含密碼或金鑰）。"""

    def __init__(self, message: str, exit_code: int = EXIT_FAILED) -> None:
        super().__init__(message)
        self.exit_code = exit_code


# ---- 共用：輸出、設定、API ----


def log(message: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {message}", flush=True)


def short(text: str, limit: int = 70) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def resolve_settings(environ: Mapping[str, str], base_url: str | None) -> dict[str, str]:
    """只從環境變數取登入帳密與位址（不讀 .env 檔）。"""
    url = (
        base_url
        or environ.get("PHASE6_SMOKE_BASE_URL")
        or environ.get("AI_SMOKE_BASE_URL")
        or f"http://127.0.0.1:{environ.get('API_HOST_PORT') or '8000'}"
    )
    email = environ.get("SEED_ADMIN_EMAIL", "")
    password = environ.get("SEED_ADMIN_PASSWORD", "")
    missing = [
        name
        for name, value in (("SEED_ADMIN_EMAIL", email), ("SEED_ADMIN_PASSWORD", password))
        if not value
    ]
    if missing:
        raise SmokeError(
            "缺少環境變數 " + "、".join(missing) + "：請先 `set -a; source .env; set +a`。",
            EXIT_USAGE,
        )
    return {"base_url": url.rstrip("/"), "email": email, "password": password}


def api_data(response: Any, action: str, *, usage_hint: str | None = None) -> Any:
    """取統一回應格式的 data；失敗時丟出帶 code／message 的 SmokeError（不含請求內容）。"""
    try:
        body = response.json()
    except ValueError:
        body = {}
    if response.status_code >= 400 or not body.get("success", False):
        error = body.get("error") or {}
        text = (
            f"{action}失敗：HTTP {response.status_code} "
            f"{error.get('code', '')} {error.get('message', '')}"
        )
        if usage_hint:
            text += f"\n  提示：{usage_hint}"
        raise SmokeError(text.strip())
    return body.get("data")


def open_client(settings: Mapping[str, str]) -> Any:
    try:
        import httpx
    except ImportError:
        raise SmokeError(
            "需要 httpx；請在 apps/api 用 uv 執行：\n"
            "  cd apps/api && uv run --frozen python ../../scripts/phase6-smoke.py <子指令>",
            EXIT_USAGE,
        ) from None
    client = httpx.Client(base_url=settings["base_url"], timeout=httpx.Timeout(30.0, read=120.0))
    log(f"登入 {settings['base_url']}（{settings['email']}）")
    try:
        login = client.post(
            "/api/v1/auth/login",
            json={"identifier": settings["email"], "password": settings["password"]},
        )
    except httpx.HTTPError as exc:
        client.close()
        raise SmokeError(
            f"連不上 {settings['base_url']}（{type(exc).__name__}）；"
            "api 啟動了嗎？見 README「Phase 6 手動驗證」。",
            EXIT_USAGE,
        ) from None
    try:
        token = api_data(login, "登入")["access_token"]
    except SmokeError:
        client.close()
        raise
    client.headers["Authorization"] = f"Bearer {token}"
    return client


def poll(deadline: float, interval: float = 3.0) -> bool:
    """睡一個間隔；還有時間回 True，已逾時回 False。"""
    if time.monotonic() >= deadline:
        return False
    time.sleep(min(interval, max(0.0, deadline - time.monotonic())))
    return True


# ---- 情境 (a)：文件確認 → 事件 → n8n → 通知 ----


def load_demo_flow(smtp_connection_id: str) -> dict[str, Any]:
    try:
        text = DEMO_FLOW_FILE.read_text(encoding="utf-8")
    except OSError as exc:
        raise SmokeError(
            f"讀不到示範流程：{DEMO_FLOW_FILE}（{exc.strerror}）", EXIT_USAGE
        ) from None
    definition: dict[str, Any] = json.loads(text.replace(SMTP_PLACEHOLDER, smtp_connection_id))
    return definition


def find_flow(client: Any, project_id: str, name: str) -> dict[str, Any] | None:
    flows = api_data(
        client.get(f"/api/v1/projects/{project_id}/automation-flows", params={"page_size": 100}),
        "列出自動化流程",
    )
    for flow in flows:
        if flow["name"] == name and flow["trigger_event_type"] == EVENT_TYPE:
            found: dict[str, Any] = flow
            return found
    return None


def run_notify(args: argparse.Namespace, settings: Mapping[str, str]) -> int:
    started = time.monotonic()
    deadline = started + args.timeout
    project_id: str = args.project_id
    with closing(open_client(settings)) as client:
        project = api_data(client.get(f"/api/v1/projects/{project_id}"), "讀取 Project")
        members = api_data(client.get(f"/api/v1/projects/{project_id}/members"), "讀取成員")
        owners = [m for m in members if m["role"] == "owner"]
        log(
            f"Project：{project['name']}；Project Owner：{', '.join(m['username'] for m in owners)}"
        )

        # 1. 找或建流程
        created_flow = False
        flow = find_flow(client, project_id, args.flow_name)
        if flow is None:
            if not args.smtp_connection_id:
                raise SmokeError(
                    f"這個 Project 沒有名為「{args.flow_name}」的流程：請加 --smtp-connection-id "
                    "（自動化中心 › API 整合裡 smtp 連線的 ID，且允許這個 Project），"
                    "腳本會用示範流程建立。",
                    EXIT_USAGE,
                )
            flow = api_data(
                client.post(
                    f"/api/v1/projects/{project_id}/automation-flows",
                    json={
                        "name": args.flow_name,
                        "description": "phase6-smoke 建立；跑完會刪除",
                        "trigger_event_type": EVENT_TYPE,
                        "definition": load_demo_flow(args.smtp_connection_id),
                        "note": "phase6-smoke",
                    },
                ),
                "建立示範流程",
            )
            created_flow = True
            log(f"已建立示範流程 {flow['id']}")
        flow_id: str = flow["id"]

        # 2. 啟用（n8n 推送）；從這裡開始，失敗或結束都要還原腳本做過的事
        activated_here = False
        try:
            if flow["status"] != "active":
                log("啟用流程（平台把流程推送到 n8n）…")
                api_data(
                    client.post(f"/api/v1/automation-flows/{flow_id}/activate"),
                    "啟用流程",
                    usage_hint="N8N_API_KEY 要先在 n8n 介面建立並填入 .env；n8n 要在執行；"
                    "含平台節點的流程需要 n8n-nodes-build 已裝好節點套件。",
                )
                activated_here = True
            return _notify_confirm_and_wait(client, args, project_id, flow_id, deadline)
        finally:
            if not args.keep_flow:
                cleanup_flow(client, flow_id, activated_here, created_flow)


def _notify_confirm_and_wait(
    client: Any, args: argparse.Namespace, project_id: str, flow_id: str, deadline: float
) -> int:
    specs = api_data(
        client.get(
            f"/api/v1/projects/{project_id}/specifications",
            params={"status": "draft", "latest": "true"},
        ),
        "列出草稿文件",
    )
    if not specs:
        raise SmokeError(
            "這個 Project 沒有草稿狀態的規格文件可以確認（已確認的文件重複確認不會再發事件）。"
            "先用 `scripts/ai-smoke.py` 產生文件（它會印出 Project ID），再用那個 Project 執行。",
            EXIT_USAGE,
        )
    spec = next((s for s in specs if s["document_type"] == "prd"), specs[0])
    baseline = {
        r["id"]
        for r in api_data(client.get(f"/api/v1/automation-flows/{flow_id}/runs"), "讀取執行紀錄")
    }

    log(
        f"確認文件 {spec['filename']} v{spec['version']}"
        f"（會在同一個交易寫 outbox 事件 {EVENT_TYPE}）"
    )
    api_data(client.post(f"/api/v1/specifications/{spec['id']}/confirm"), "確認文件")

    log("等待 event-dispatcher 投遞 → n8n 執行流程 → 回報執行結果…")
    while True:
        runs = api_data(client.get(f"/api/v1/automation-flows/{flow_id}/runs"), "讀取執行紀錄")
        fresh = [r for r in runs if r["id"] not in baseline]
        done = [r for r in fresh if r["status"] in ("succeeded", "failed")]
        if done:
            run = done[0]
            break
        if not poll(deadline):
            print(
                "\n==== phase6-smoke notify：逾時 ====\n"
                "沒有在時限內看到新的執行紀錄。依序檢查：event-dispatcher 是否在跑"
                "（`docker compose logs event-dispatcher`）、n8n 是否健康、流程是否 active、"
                "`N8N_WEBHOOK_URL` 是否為空（空＝不投遞）、事件是否卡在 outbox。",
                file=sys.stderr,
            )
            return EXIT_TIMEOUT

    ok = run["status"] == "succeeded"
    print("\n==== phase6-smoke notify 結果 ====")
    print(
        f"n8n 執行：{run['status']}（run {run['id']}，n8n execution {run.get('n8n_execution_id')}）"
    )
    if run.get("error"):
        print(f"錯誤：{short(str(run['error']), 200)}")
    if ok:
        print(
            "事件已投遞、n8n 已執行並回報成功。\n"
            "**通知信有沒有真的收到，腳本無法代為驗證**：請到 Project Owner 的信箱確認"
            "（伺服器若設了 NOTIFICATIONS_REDIRECT_TO，信會在測試信箱，內容頂部標示原收件人）；"
            "也可以查 `notification_deliveries`（status = sent）。"
        )
    return EXIT_OK if ok else EXIT_FAILED


def cleanup_flow(client: Any, flow_id: str, activated_here: bool, created_flow: bool) -> None:
    """還原腳本做過的事：本次啟用的就停用；本次建立的就刪除。清理失敗只警告。"""
    try:
        if activated_here or created_flow:
            client.post(f"/api/v1/automation-flows/{flow_id}/deactivate")
        if created_flow:
            client.delete(f"/api/v1/automation-flows/{flow_id}")
            log("已刪除本次建立的示範流程")
        elif activated_here:
            log("已停用本次啟用的流程")
    except Exception as exc:  # 清理不能蓋掉主要結果
        log(f"警告：清理流程失敗（{type(exc).__name__}），請到自動化中心手動處理 {flow_id}")


# ---- 情境 (b)：知識文件 → 需求分析引用 ----


def wait_document_ready(client: Any, document_id: str, timeout: int) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while True:
        doc: dict[str, Any] = api_data(
            client.get(f"/api/v1/knowledge/documents/{document_id}"), "讀取知識文件"
        )
        if doc["processing_status"] in ("ready", "failed"):
            return doc
        if not poll(deadline, 2.0):
            raise SmokeError(
                f"文件處理超過 {timeout} 秒仍是 {doc['processing_status']}：worker 在跑嗎？",
                EXIT_TIMEOUT,
            )


def run_knowledge(args: argparse.Namespace, settings: Mapping[str, str]) -> int:
    started = time.monotonic()
    if args.file is not None:
        try:
            body = args.file.read_bytes()
        except OSError as exc:
            raise SmokeError(f"讀不到 --file：{args.file}（{exc.strerror}）", EXIT_USAGE) from None
        filename = args.file.name
    else:
        body, filename = SAMPLE_DOCUMENT.encode("utf-8"), SAMPLE_FILENAME
    title = args.title or f"{SAMPLE_TITLE} {datetime.now():%m%d%H%M%S}"

    with closing(open_client(settings)) as client:
        options = api_data(client.get("/api/v1/knowledge/options"), "讀取知識庫選項")
        if args.classification in options["cloud_blocked_classifications"]:
            raise SmokeError(
                f"分級 {args.classification} 在伺服器端被設為不送雲端"
                "（KNOWLEDGE_CLOUD_BLOCKED_CLASSIFICATIONS），"
                "文件不會產生向量；請改用 --classification 指定未封鎖的分級。",
                EXIT_USAGE,
            )

        # 1. 上傳 → 處理
        log(f"上傳知識文件「{title}」（{args.classification}、全公司）")
        document = api_data(
            client.post(
                "/api/v1/knowledge/documents",
                data={"title": title, "classification": args.classification, "department_id": ""},
                files={"file": (filename, body, "text/markdown")},
            ),
            "上傳知識文件",
        )
        document_id: str = document["id"]
        project_id: str | None = None
        try:
            log("等待 worker 切段並呼叫 Voyage embedding…")
            document = wait_document_ready(client, document_id, args.embed_timeout)
            if document["processing_status"] == "failed":
                raise SmokeError(
                    f"文件處理失敗：{document.get('processing_error')}"
                    "（常見原因：api／worker 沒有 embedding 供應商的 key、每月預算已滿）"
                )
            if not document["ai_usable"]:
                raise SmokeError("文件已處理但標示為『不可被 AI 使用』（分級被封鎖）")
            log(f"文件可用：{document['chunk_count']} 個段落")

            # 2. 檢索
            hits = api_data(
                client.post("/api/v1/knowledge/search", json={"query": args.query, "limit": 5}),
                "檢索知識庫",
                usage_hint="embedding 供應商的 key 沒設定時回 503。",
            )
            hit_list: list[dict[str, Any]] = hits["hits"] if isinstance(hits, dict) else hits
            ours = [h for h in hit_list if h["document_id"] == document_id]
            for hit in hit_list:
                mark = "★" if hit["document_id"] == document_id else " "
                log(
                    f"  {mark} 分數 {hit['score']:.3f}："
                    f"{hit['document_title']} 第 {hit['ordinal']} 段"
                )
            if not ours:
                raise SmokeError(f"檢索「{args.query}」沒有命中剛上傳的文件")
            log(
                f"檢索命中：最高分 {max(h['score'] for h in ours):.3f}"
                "（可用來校準 KNOWLEDGE_AGENT_MIN_SCORE）"
            )

            # 3. 需求分析引用
            project = api_data(
                client.post(
                    "/api/v1/projects",
                    json={
                        "name": f"Phase6 Smoke {datetime.now():%Y-%m-%d %H:%M:%S}",
                        "description": "phase6-smoke 自動建立",
                    },
                ),
                "建立 Project",
            )
            project_id = project["id"]
            return analyse_and_check(client, args, project["id"], document, title, started)
        finally:
            cleanup_knowledge(client, args, document_id, project_id)


def analyse_and_check(
    client: Any,
    args: argparse.Namespace,
    project_id: str,
    document: Mapping[str, Any],
    title: str,
    started: float,
) -> int:
    generated = api_data(
        client.post(
            "/api/v1/ai/generate", json={"project_id": project_id, "request": args.request}
        ),
        "送出需求",
        usage_hint="ANTHROPIC_API_KEY 沒設定、或本月預算已滿。",
    )
    task_id: str = generated["task_id"]
    conversation_id: str = generated["conversation_id"]
    log(f"任務 {task_id} 已受理，等待 Requirement Agent（會先檢索知識庫）…")

    deadline = time.monotonic() + args.timeout
    replies = 0
    at_gate = False
    while True:
        task = api_data(client.get(f"/api/v1/ai/tasks/{task_id}"), "查詢任務")
        status = task["status"]
        if status in TERMINAL_TASK_STATUSES:
            break
        if (
            status == "waiting_user"
            and (task.get("result") or {}).get("waiting_reason") == DOCUMENTS_WAITING_REASON
        ):
            at_gate = True
            log("需求文件已產出，任務停在確認文件閘門（不繼續生成應用）")
            break
        waiting = [c for c in task.get("children", []) if c["status"] == "waiting_user"]
        if status == "waiting_user" or waiting:
            if replies >= args.max_replies:
                raise SmokeError("Agent 回問釐清問題，已達 --max-replies，沒有回覆", EXIT_TIMEOUT)
            replies += 1
            log(f"Agent 回問釐清問題，自動回覆第 {replies} 次")
            api_data(
                client.post(
                    f"/api/v1/conversations/{conversation_id}/messages",
                    json={"content": DEFAULT_AUTO_REPLY, "reply_to_task_id": task_id},
                ),
                "回覆釐清問題",
            )
        if not poll(deadline, 4.0):
            raise SmokeError(f"超過 --timeout（{args.timeout} 秒）", EXIT_TIMEOUT)

    usage = task["usage"]
    print("\n==== phase6-smoke knowledge 結果 ====")
    shown = "需求文件已產出（停在確認文件閘門）" if at_gate else status
    print(
        f"任務：{shown}；耗時 {time.monotonic() - started:.1f} 秒；"
        f"Token 輸入 {usage['input_tokens']}／輸出 {usage['output_tokens']}；"
        f"成本 NT${float(usage['cost_twd']):.4f}"
    )
    if at_gate and not args.keep:
        # 不留下停在閘門的任務：取消（只影響這個測試 Project）
        client.post(f"/api/v1/ai/tasks/{task_id}/cancel")
        log("已取消停在確認文件閘門的任務")
    if status != "succeeded" and not at_gate:
        error = task.get("error") or {}
        print(f"任務失敗：{error.get('code')} {error.get('message')}")
        return EXIT_FAILED

    requirement: dict[str, Any] = next(
        (c for c in task.get("children", []) if c.get("stage") == "requirement"), {}
    )
    result = requirement.get("result") or {}
    citations: list[dict[str, Any]] = result.get("citations") or []
    print(f"檢索到的段落數（knowledge_hits）：{result.get('knowledge_hits')}")
    print(f"結構化引用（citations）：{len(citations)} 筆")
    for citation in citations:
        print(f"  - {citation.get('title')}（文件 {citation.get('document_id')}）")

    specs = api_data(
        client.get(
            f"/api/v1/projects/{project_id}/specifications",
            params={"conversation_id": conversation_id},
        ),
        "列出文件",
    )
    with_section = []
    for spec in specs:
        detail = api_data(client.get(f"/api/v1/specifications/{spec['id']}"), "讀取文件")
        if "## 引用來源" in (detail.get("content") or ""):
            with_section.append(spec["filename"])
    print(f"有「## 引用來源」區塊的文件：{', '.join(with_section) or '（沒有）'}")

    cited = any(c.get("document_id") == document["id"] for c in citations)
    if cited and with_section:
        print(f"通過：需求分析引用了剛上傳的「{title}」。")
        print(
            "**內容品質（引用是否貼切、有沒有捏造）腳本無法判斷**，"
            "請打開文件人工檢視（專案頁的 AI 工作區）。"
        )
        return EXIT_OK
    print(
        "未通過：需求分析完成但沒有引用剛上傳的文件。可能原因：Agent 判斷與需求無關、"
        "相似度低於 KNOWLEDGE_AGENT_MIN_SCORE（上面檢索的分數可對照）、模型沒有回報引用編號。"
    )
    return EXIT_FAILED


def cleanup_knowledge(
    client: Any, args: argparse.Namespace, document_id: str, project_id: str | None
) -> None:
    """預設把測試用的知識文件刪除（軟刪除並清向量）、Project 封存；--keep 保留供人工檢視。"""
    try:
        if not args.keep:
            client.delete(f"/api/v1/knowledge/documents/{document_id}")
            log("已刪除測試用的知識文件")
            if project_id is not None:
                client.delete(f"/api/v1/projects/{project_id}")
                log("已封存測試用的 Project")
        else:
            log(f"保留測試資料：知識文件 {document_id}、Project {project_id}")
    except Exception as exc:
        log(f"警告：清理失敗（{type(exc).__name__}），請到畫面手動處理")


# ---- 進入點 ----


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="phase6-smoke.py",
        description=(
            "Phase 6 手動冒煙測試（CI 不跑；需要真 n8n／SMTP／Voyage／Anthropic，會花一點錢）。"
        ),
    )
    parser.add_argument(
        "--base-url", help="api 位址；預設 PHASE6_SMOKE_BASE_URL → AI_SMOKE_BASE_URL → 127.0.0.1"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    notify = sub.add_parser("notify", help="文件確認 → 事件 → n8n → 通知 Project Owner")
    notify.add_argument(
        "--project-id",
        required=True,
        help="要確認文件的 Project（需有草稿規格文件；可由 ai-smoke.py 產生）",
    )
    notify.add_argument(
        "--smtp-connection-id",
        help="smtp 外部連線 ID（Project 要在它的允許清單內）；Project 還沒有示範流程時必填",
    )
    notify.add_argument(
        "--flow-name", default=DEMO_FLOW_NAME, help=f"流程名稱（預設：{DEMO_FLOW_NAME}）"
    )
    notify.add_argument(
        "--timeout", type=int, default=180, help="等 n8n 執行結果的秒數（預設 180）"
    )
    notify.add_argument(
        "--keep-flow", action="store_true", help="跑完不要停用／刪除腳本啟用或建立的流程"
    )

    knowledge = sub.add_parser("knowledge", help="上傳知識文件 → 檢索 → 需求分析引用")
    knowledge.add_argument("--file", type=Path, help="要上傳的文件（預設用內建的差旅費用範例）")
    knowledge.add_argument("--title", help="文件標題（預設：範例標題＋時間）")
    knowledge.add_argument(
        "--classification", default="internal", choices=("public", "internal", "confidential")
    )
    knowledge.add_argument(
        "--query", default=DEFAULT_QUERY, help=f"檢索用的問題（預設：{DEFAULT_QUERY}）"
    )
    knowledge.add_argument(
        "--request", default=DEFAULT_REQUEST, help="需求分析用的需求（要和文件內容相關）"
    )
    knowledge.add_argument(
        "--embed-timeout", type=int, default=180, help="等文件處理完成的秒數（預設 180）"
    )
    knowledge.add_argument(
        "--timeout", type=int, default=900, help="等需求分析完成的秒數（預設 900）"
    )
    knowledge.add_argument(
        "--max-replies", type=int, default=2, help="最多自動回覆釐清問題幾次（預設 2）"
    )
    knowledge.add_argument("--keep", action="store_true", help="跑完保留測試用的知識文件與 Project")
    return parser


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    environ = os.environ if environ is None else environ
    try:
        if getattr(args, "timeout", 1) < 1 or getattr(args, "embed_timeout", 1) < 1:
            raise SmokeError("--timeout／--embed-timeout 必須 >= 1", EXIT_USAGE)
        settings = resolve_settings(environ, args.base_url)
        if args.command == "notify":
            return run_notify(args, settings)
        return run_knowledge(args, settings)
    except SmokeError as exc:
        print(f"錯誤：{exc}", file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        print("已中止（腳本建立的測試資料請到畫面確認是否要清理）。", file=sys.stderr)
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
