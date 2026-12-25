# Phase 2 報告：AI 工作區與需求分析

日期：2026-12-25　｜　範圍：issue #24（子票 #25～#32）

## 摘要

Phase 2 的程式與文件已完成：員工可以在 Project 的 AI 工作區用一句話（可附文件）描述需求，Orchestrator 建立任務、Requirement Agent 回問釐清並產出 PRD、SRS、使用者故事、驗收條件、業務規則五份文件與結構化 JSON，進度、Token 與成本經 SSE 即時顯示；IT Admin 有 AI Agent 中心（Agent 管理、任務管理、模型管理）。所有模型呼叫經 AI Gateway（Anthropic 為主，ADR-0014），遮罩、預算、熔斷、成本追溯都在 Gateway。

但**驗收尚未通過**：

1. **真模型沒有跑過。** 所有測試與驗證都用假 Provider，「輸入『建立設備管理系統』產生完整需求規格」的**品質**沒有任何證據；`scripts/ai-smoke.py` 用真 API key 跑一次（issue #32 的 ⏳ 項目）要由 owner 事後執行。
2. **GitHub Actions 一次都沒有實際執行**（帳戶計費問題），Phase 2 的 7 個 PR 都是在 CI 紅燈（job 沒啟動）下合併，`main` 沒有經過 CI 驗證。
3. **Docker image 沒有 build 過、compose（含新的 `worker` 服務）沒有啟動過。** 附件 volume 權限、worker healthcheck、`make up` 帶 `ENGINE_VERSION` 都只做過靜態檢查。

## 1. 已完成

| 票 | PR | 內容 |
|---|---|---|
| #26 | #33 | P2-b：對話、訊息、附件（白名單、抽文字、縮圖）、工作區三欄骨架；migration 0004 |
| #25 | #34 | P2-a：AI Gateway（`integrations/llm`）、Anthropic provider、規則式遮罩、`llm_calls`、模型管理頁；migration 0005 |
| #30 | #35 | P2-f：AI Agent 中心 › Agent 管理（`PATCH`、啟用／停用、7 日成本、稽核） |
| #27 | #36 | P2-c：Orchestrator、Requirement Agent（LangGraph）、Celery worker、SSE、五份文件；migration 0006 |
| #29 | #37 | P2-e：取消／重新執行／人工接管、Token 預算與逾時、同時執行上限與排隊、每月成本上限、SSE 重連 |
| #31 | #38 | P2-g：任務管理與執行日誌（含遮罩）、Dashboard AI 數字 |
| #28 | #39 | P2-d：釐清問答、修改指令產生新版本、文件確認、專案上下文；migration 0007 |
| #32 | 本 PR | P2-h：七份文件對齊程式、`AGENTS_CATALOG.md`、`scripts/ai-smoke.py`、本報告、CI pip-audit 例外 |

## 2. 專案目錄（Phase 2 後的變化）

```
apps/api              FastAPI 後端（新增 /ai、/conversations、/attachments、/specifications、/agents 等）
apps/web              Next.js 前端（新增 AI 工作區、AI Agent 中心三頁、Dashboard AI 數字）
apps/agent-engine     已實作：Orchestrator（A01）、Requirement Agent（A02）
apps/worker           已實作：Celery worker、任務執行、併發名額
integrations/llm      已實作：AI Gateway、Providers、遮罩、假 Provider
apps/{generator,runtime}                    只有 README
integrations/{entra-id,git,n8n,storage}     只有 README
packages/shared-types                       已實作（含 SSE 事件型別）
database/             migration 0001～0007、seed（含 12 個 Agent）
scripts/              check-compose.sh、verify-seed-idempotent.sh、ai-smoke.py
docs/                 九份開發文件（新增 AGENTS_CATALOG.md）、adr/、agents/
```

資料表共 21 張（見 `docs/ERD.md`）；端點清單與錯誤碼見 `docs/API_SPEC.md`；Agent 清單見 `docs/AGENTS_CATALOG.md`。

## 3. 技術版本（Phase 2 新增，依 lockfile）

| 項目 | 版本 |
|---|---|
| LangGraph | 1.3.6 |
| Celery（redis） | 5.7.0 |
| anthropic SDK | 2.25.0 |
| Pillow／pypdf／python-docx／openpyxl | 13.0.0／7.4.2／1.2.0／3.1.5 |
| react-markdown／remark-gfm | `^10.1.0`／`^4.0.1`（`apps/web/package.json` 的範圍） |
| 預設模型 | `claude-sonnet-5-5`（深度推理的 Agent 可設 `claude-opus-5-5`） |

其餘（FastAPI、SQLAlchemy、Next.js、PostgreSQL、Redis…）同 `PHASE_0_REPORT.md`。

## 4. 測試與 CI 結果

### CI（GitHub Actions）：全部失敗，job 沒有啟動

Phase 2 期間的 run（節錄；每個 PR 都有 pull_request 與合併後 push 兩個 run，結果相同）：

| Run | 觸發 | commit | 結果 |
|---|---|---|---|
| [51740626521](https://github.com/yaotony/jb-one/actions/runs/51740626521) | PR（#36） | `c0b94a6` | failure |
| [51744033470](https://github.com/yaotony/jb-one/actions/runs/51744033470) | PR（#37） | `1ad103b` | failure |
| [51746387119](https://github.com/yaotony/jb-one/actions/runs/51746387119) | PR（#38） | `4e27bdb` | failure |
| [51747283690](https://github.com/yaotony/jb-one/actions/runs/51747283690) | PR（#39） | `98dfd31` | failure |
| [51747446156](https://github.com/yaotony/jb-one/actions/runs/51747446156) | push `main`（#39 合併） | `390155c` | failure |

run 51747446156 的三個 job（frontend、backend、infrastructure）都是 0 個 step、annotation 為：

> The job was not started because recent account payments have failed or your spending limit needs to be increased. Please check the 'Billing & plans' section in your settings

也就是說 lint、測試、`alembic check`、seed 冪等、compose 檢查、gitleaks、pip-audit **在 CI 上都沒有跑過**。本報告的所有數字都是本機驗證，不是 CI 結果。

### 各 PR 的本機驗證

每個 PR 都在 scratchpad 內的臨時 PostgreSQL 15 與 fakeredis TCP 伺服器上驗證（`REQUIRE_SERVICES=1`，做法見 `docs/DEVELOPMENT.md`），後端 ruff check／format、mypy（api、database、integrations/llm、agent-engine、worker）、`alembic upgrade head`、`alembic check`、seed 冪等腳本與前端 `pnpm lint`／`typecheck`／`test`／`build` 在各 PR 描述中都記為通過：

| PR | 票 | 後端 pytest | 前端 vitest |
|---|---|---|---|
| #33 | #26 | 240 通過 | 185 通過 |
| #34 | #25 | 317 通過（合併 #26 後） | 196 通過 |
| #35 | #30 | 323 通過 | 206 通過 |
| #36 | #27 | 359 通過 | 212 通過 |
| #37 | #29 | 369 通過 | 225 通過 |
| #38 | #31 | 381 通過 | 248 通過 |
| **#39（最終）** | #28 | **398 通過** | **254 通過** |

**最終數字：後端 398、前端 254**（引用 PR #39 描述）。本 PR 只改文件、腳本與 CI 設定，沒有改任何後端或前端程式碼。

### 本 PR（#32）自己的本機驗證（2026-12-25，臨時 PostgreSQL 15＋fakeredis，`REQUIRE_SERVICES=1`）

| 項目 | 結果 |
|---|---|
| `make lint`（ruff check、ruff format --check、三組 mypy） | 通過 |
| `alembic upgrade head`（0001→0007）、`alembic check` | 通過（No new upgrade operations） |
| `scripts/verify-seed-idempotent.sh` | 通過 |
| `uv run pytest -q -rs` | **398 passed**（約 3 分鐘）；這次**沒有**重跑前端（沒有改前端程式碼），前端數字引用 PR #39 |
| pip-audit（與 CI 相同指令） | 不排除時只回報 `pillow 13.0.0`／CVE-2026-137940；加 `--ignore-vuln CVE-2026-137940` 後通過（`No known vulnerabilities found, 1 ignored`） |
| `ai-smoke.py --dry-run` | 通過：假 Provider 走完 Requirement Agent，輸出五份 Markdown＋`REQUIREMENTS.json` 的路徑、Token（輸入 2100／輸出 3520）與成本 |
| `ai-smoke.py` 真實模式（對 in-process uvicorn＋假 Provider＋Celery eager，**不是真模型**） | 通過兩種情境：一次到底；Agent 回問釐清→自動回覆→接續完成；另驗證 `--max-replies 0`（結束碼 3）、缺帳密／連不上／參數錯誤（結束碼 2） |
| `docker compose config`、image build、compose 啟動 | **沒有執行**（依規定不執行 docker） |
| 文件 mermaid 圖（ARCHITECTURE 6 張、ERD 1 張） | 用 mermaid 11 的 `mermaid.parse()` 檢查語法全部通過；沒有實際渲染成圖片看版面 |

### Phase 2 驗收（#24）對照

| 驗收 | 狀態 |
|---|---|
| AI 工作區三欄、對話、附件、SSE 進度、五份文件預覽、釐清、修改指令、版本與確認 | 程式完成；後端以假 Provider 的整合測試驗證事件序列與狀態，前端以渲染測試（mock EventSource）驗證；**沒有在瀏覽器實際看過** |
| 所有模型呼叫經 Gateway、遮罩、`llm_calls` 不含原文、API key 不出現在回應／日誌／稽核 | 以測試驗證（`test_llm_masking.py`、`test_llm_gateway.py`、`test_ai_api.py`） |
| 取消／重試／接管、預算、逾時、併發排隊（第 11 個排隊）、每月上限 | 以假 Provider 測試驗證；**真實 Celery worker 行程沒有在多行程下跑過**（測試用 eager 模式） |
| 12 個 Agent 清單、只有 A01、A02 可啟用、IT Admin 可調設定 | 測試驗證 |
| **輸入「建立設備管理系統」產生完整需求規格與功能拆解** | **⏳ 未驗證品質**：流程與格式已驗證，內容品質需 owner 用真模型跑 `scripts/ai-smoke.py` 後判斷 |

## 5. 尚未完成／未驗證

- ⏳ **用真 API key 跑 `scripts/ai-smoke.py`**（issue #32 驗收的最後一項）：確認五份文件的內容品質、釐清問題問得對不對、修改指令的差異說明、Token 與成本是否在預算內。
- **真模型品質**：PRD 好不好、釐清是否多餘、專案摘要準不準、遮罩是否漏掉實際文件中的個資。
- **docker 實跑**：`docker compose config`、`scripts/check-compose.sh`、api／web image build、`worker` 容器啟動與 healthcheck（`celery inspect ping`）、附件 volume 權限（api 可寫、worker 唯讀）、`make up` 帶 `ENGINE_VERSION`。
- **瀏覽器畫面**：工作區三欄與斷點（1100px、820px）、右欄工單、文件預覽、AI Agent 中心三頁、Dashboard 新數字——只有渲染測試，沒有截圖或人工看過。
- **真 Entra ID SSO**：Phase 1 就沒有用真租戶驗證過（用本機簽發的假 ID Token 測）。
- **真 Anthropic 的「測試連線」**、串流、tool use 與視覺辨識行為：只用假 Provider 測。
- **GitHub Actions**：全部 job 沒有啟動；pip-audit 例外（CVE-2026-137940）是否在 CI 上通過，要等帳務恢復後看第一次實際執行。
- **真實多行程的 worker**：併發名額（Redis sorted set）、取消旗標、重送（`acks_late`）在真 Celery＋真 Redis 下的行為沒有驗證。
- 文件的 mermaid 圖只做了語法解析，沒有渲染後人工檢視版面（ERD 的 21 張表連線較多，可能需要調整）。

## 6. 已知問題

1. **CI 因帳單問題無法執行**（同 Phase 0）。
2. **pillow 13.0.0 有 CVE-2026-137940，目前沒有修正版本**：`pip-audit` 不排除就會永遠紅燈。本 PR 在 CI 加 `--ignore-vuln CVE-2026-137940`，理由、暴露面與解除條件記在 workflow 註解與 `docs/SECURITY.md`；pillow 發布修正版後要升版並移除排除。
3. **worker 掛掉時，running 的任務需要人工接管**：取消旗標要由 worker 處理，worker 不在時任務會停在 running；目前出口是 IT Admin 的「人工接管」（`ai.tasks.manage`）。沒有逾時回收機制。
4. **`users.auth_provider` 是舊欄位**：ADR-0013 之後沒有任何程式讀寫它（只剩 ORM 定義與預設值 `local`）。要移除需要 migration，另開 issue。
5. **Nginx 之後的 uvicorn 來源 IP**：api 的 Dockerfile 以 `--proxy-headers` 啟動，但 uvicorn 預設只信任 `127.0.0.1` 轉來的 `X-Forwarded-For`；Nginx 在另一個 container 時，rate limit 與稽核的 IP 會是 Nginx 的位址。建立 Nginx 時要設 `--forwarded-allow-ips`（限 Nginx 位址）並驗證稽核 IP；Nginx 的 access log 也要避免記到 SSE 的 `ticket` query。
6. **`apps/web/middleware.ts` 要改名 `proxy.ts`**：Next.js 16 起這個檔案慣例改稱 proxy，目前還沒改名（登入導向邏輯本身沒問題）。
7. **前端與 API 必須同站（same-site）**：refresh token cookie 是 SameSite=Strict、Path `/api/v1/auth`，SSO 的 state cookie 也依賴同站；前端與 API 若在不同站（不同 registrable domain）部署，`/auth/refresh` 帶不到 cookie，登入狀態無法維持。正式環境規劃網域時要一起考慮，`CORS_ORIGINS` 與 `FRONTEND_URL` 也要對上。
8. **A01 的 `agents` 設定列沒有作用**：Orchestrator 不呼叫模型，父任務的預算與逾時是可執行子任務的加總；只有 A01 的 `max_retries` 被拿來當重新執行上限。Agent 管理頁仍允許調整 A01 的模型、Token 預算、逾時，容易誤導。
9. **API key 在 api 與 worker 兩個程序的環境變數**（compose 共用同一組 anchor）；issue #24 寫的是「不進 agent-engine 的程序環境變數」，但 agent-engine 與 Gateway 同在 worker 程序內執行，隔離只在程式碼層面（agent-engine 不讀它），沒有自動測試強制。
10. **遮罩是規則式**：不含姓名、地址、護照、生日；**圖片像素不遮罩**（圖片以 base64 送 Anthropic 辨識，只有回傳文字會遮罩）。
11. 圖片以外的附件沒有病毒掃描（第一版刻意不做）。
12. 規格書 5.1 的 `created_by`、`deleted_at` 仍未全面實作；`updated_at` 沒有資料庫 trigger（同 Phase 0）。
13. `apps/agent-engine/jb_one_agents/tools/__init__.py` 的檔頭說明還寫「交給模型的只有 `submit_requirements`」，#28 之後模型另外有 `ask_clarification`；只是註解過期（本票只改文件，沒有改這個檔案）。
14. 沒有 Idempotency Key（規格書 6.11）；列表端點的分頁與排序各自實作。

## 7. 安全風險

完整清單見 `docs/SECURITY.md`。最需要注意的：

- 資安掃描（gitleaks、pip-audit）目前沒有在跑；pip-audit 還有一個已知例外（pillow）。
- 模型 API key 在 api 與 worker 的環境變數；能進 container 的人看得到。
- 遮罩涵蓋有限，圖片不遮罩；使用說明要提醒使用者不要上傳含個資的截圖。
- 後端仍用 PostgreSQL 超級使用者連線；沒有 HTTPS；正式環境不會拒絕範例密碼。

## 8. 代為決定（執行各票的 agent 自行判斷，請 owner 過目）

- Gateway 放獨立套件 `integrations/llm`（`jb_one_llm`），不放 `apps/api`（#25）。
- 預算超過回 402 `AI_BUDGET_EXCEEDED`；逾時不重試但計入熔斷；429 重試但不計熔斷；Agent 預設模型、預算、逾時、重試是 agent 訂的初值（#25）。
- 預設價格放在設定預設值（Sonnet 5.5：$2／$10，Opus 5.5：$4／$20 每百萬 token），匯率 32.0（#25）。
- 能寫專案內容＝專案成員或管理者；已封存專案或對話寫入回 409（#26）。
- 不做階段自動重試；`max_retries` 只管手動「重新執行」，上限看父任務 A01（#27、#29）。
- 同一對話有進行中任務時，`POST /ai/generate` 回 409，前端改送一般訊息當補充（#27）。
- `GET /ai/tasks/{id}` 維持專案成員可看（工作區右欄需要），只把 `/logs` 收斂到發起人與管理者（#31）。
- 暫停等待回覆的那次執行記為 `succeeded`，接續是新的 attempt；checkpoint 存在子任務 `result.checkpoint`（#28）。
- 成功後一律多一次模型呼叫更新專案摘要（失敗只記警告），所以每次任務至少 2 次模型呼叫（#28）。
- 錯誤代碼：任務 `error.code` 改為原因代碼（`budget_exceeded`…），原始 Gateway 代碼放 `detail_code`（#29）。

## 9. 下一階段建議

依序：

1. owner 處理 GitHub 帳單，重跑 `main` 的 CI，紅燈就先修（特別留意 pip-audit 的 pillow 例外與 `ruff` 範圍）。
2. 在有 Docker 的機器照 README「Phase 2 啟動與驗證」完整走一次（含 `worker`、附件 volume、`make up`），確認 `/health/ready`、模型管理頁「測試連線」。
3. owner 用真 API key 跑 `scripts/ai-smoke.py`（設備管理系統案例），評估五份文件的品質；必要時調整 prompt（走 PR，ADR-0005），並確認每次任務的成本與預算（A02 預算 300,000 Token、每月上限 NT$3,000）合理。
4. 為上面「已知問題」開單：pillow 修正版追蹤、`auth_provider` 移除、worker 掛掉的逾時回收、`middleware.ts` 改 `proxy.ts`、Nginx 與 `--forwarded-allow-ips`、A01 設定列的處理。
5. 進入 **Phase 3：Application DSL 與 Metadata Runtime**（ADR-0001、0011、0012，約 6 週）：Application DSL 與 JSON Schema、Metadata Runtime（表單、列表、CRUD、權限綁定）、簽核引擎（在 Runtime 內，ADR-0011）、基本 Dashboard、測試環境部署。需要的銜接點已在 Phase 2 備好：Requirement Agent 產出的 `REQUIREMENTS.json`（`modules`、`roles`、`processes`、`entities`）、「已確認」的文件版本（Phase 3 只拿已確認版生成）、任務樹上 A03～A11 的佔位階段、`agent_executions.engine_version`。Phase 3 同時要建立應用獨立 schema 與受限的 DB Role（ADR-0001），並讓 Architect／UI／Database Agent 的 Metadata 版本實作（見 `docs/AGENTS_CATALOG.md`）。
