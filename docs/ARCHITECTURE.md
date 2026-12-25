# 系統架構

本文件分兩部分：**現在已經做出來的**（Phase 0 工程底座），以及**已決定但還沒做的**（依 `docs/adr/`）。術語見 `GLOSSARY.md`。與規格書衝突時以 ADR 為準。

## 一、目前的架構（Phase 0）

```mermaid
flowchart LR
    B[瀏覽器] -->|"127.0.0.1:3000"| W["web（Next.js 16）"]
    B -->|"fetch /health/ready（目前會被 CORS 擋，見下）"| A["api（FastAPI）127.0.0.1:8000"]
    A --> P[("postgres（PostgreSQL 18 + pgvector）")]
    A --> R[("redis（Redis 8）")]
```

| 元件 | 位置 | 內容 |
|---|---|---|
| web | `apps/web` | Next.js App Router，五個頁面 `/`、`/login`、`/dashboard`、`/projects`、`/settings`；`/dashboard` 呼叫後端健康檢查 |
| api | `apps/api` | FastAPI 應用工廠 `app.main:create_app`；目前只有健康檢查，`/api/v1` router 是空的 |
| shared-types | `packages/shared-types` | 前後端共用的回應型別，對齊 `apps/api/app/schemas/` |
| database | `database/` | Alembic migration `0001`、冪等 seed、`vector` 擴充初始化 |
| postgres、redis | `docker-compose.yml` | 只在 compose 內部網路；開發 override 才綁 `127.0.0.1` |

**已知缺口**：後端沒有 CORS 設定，瀏覽器從 `:3000` 呼叫 `:8000` 會被擋，Dashboard 的健康卡片會顯示連線錯誤。詳見 `PHASE_0_REPORT.md`。

### 後端分層

```
api/          路由（health.py、v1/）
services/     商業邏輯（依賴檢查）
repositories/ 資料存取（Phase 1 起）
models/       SQLAlchemy ORM（Alembic 依此比對）
schemas/      Pydantic 回應 schema
core/         設定、資料庫、Redis、日誌、錯誤處理
middleware/   Request ID 與存取日誌
```

- 設定一律由環境變數讀取（`core/config.py`），缺值時啟動失敗。
- 所有回應用統一格式，見 `API_SPEC.md`。
- 應用啟動**不會**執行 migration。

### 尚未建立的目錄

`apps/agent-engine`、`apps/generator`、`apps/runtime`、`apps/worker`、`integrations/*`、`packages/ui-components`、`application-dsl`、`api-client`、`config`、`infrastructure/*` 目前只有 README。前端的 API client 在 `apps/web/lib/api-client.ts`，不在 `packages/api-client`。

## 監控層（#45，Phase 7 P7-a）

```mermaid
flowchart LR
    subgraph 平台
      A["api<br/>GET /metrics"]
      W["worker（Celery prefork）<br/>:9808/metrics"]
    end
    PE[postgres-exporter] --> P[("postgres")]
    RE[redis-exporter] --> R[("redis")]
    NE["node-exporter（主機）"]
    PR[Prometheus] -->|"bearer token＋來源網段"| A
    PR -->|"bearer token＋來源網段"| W
    PR --> PE & RE & NE
    PR --> AM["Alertmanager（目前只收不送）"]
    A & W -->|"JSON 日誌（stdout）"| D[("Docker json-file")]
    PT[promtail] -->|"讀檔，不掛 Docker socket"| D
    PT --> L[Loki]
    G["Grafana（IT Admin 獨立帳號）"] --> PR & L
```

| 項目 | 做法 |
|---|---|
| 指標 | api 的 `/metrics`：HTTP（路徑樣板、方法、狀態碼、延遲直方圖）、api 程序內的 AI Gateway、Celery 佇列長度與熔斷狀態（抓取時讀 Redis）。worker 主程序的指標 server（`WORKER_METRICS_PORT`，預設 9808）：Celery 任務數、耗時、等待時間、執行中數量、worker 程序內的 AI Gateway；prefork 子程序經 `PROMETHEUS_MULTIPROC_DIR` 彙總 |
| AI Gateway 指標 | `jb_one_llm.metrics`：呼叫（provider、model、agent_code、結果）、失敗（錯誤代碼）、Token、成本（NT$）、耗時、熔斷開路／拒絕次數。只記數字與分類，不記內容 |
| 指標權限 | 來源 IP 在 `METRICS_ALLOWED_CIDRS` 且帶 `Authorization: Bearer <METRICS_TOKEN>`，否則 403；不在 OpenAPI（見 `SECURITY.md`） |
| 日誌 | api 與 worker 同一種 JSON（`app.core.logging`），帶 `request_id`；api 發佈 Celery 任務時把 request_id 放進訊息 header，worker 綁回日誌上下文，另帶 `task_id`、`agent_code`、`celery_task_id`。promtail 依 compose 服務名稱設 Loki 的 `service` 標籤 |
| 部署 | compose profile `monitoring`（`.env.example` 預設啟用）：prometheus、alertmanager、grafana、loki、promtail、postgres-exporter、redis-exporter、node-exporter；prod 固定版本。設定與儀表板在 `infrastructure/monitoring/` |
| 解耦 | api／worker 不 `depends_on` 監控服務、啟動時不連 Prometheus／Loki（指標被動讓人抓、日誌寫 stdout）；監控元件停掉平台照常運作 |
| 儀表板 | Grafana provisioning：平台總覽、AI 任務、資料庫與 Redis、容量 |

告警規則與 Alertmanager 的平台 webhook、異常紀錄（incident）在 P7-c；Maintenance Agent 讀 Prometheus／Loki 的查詢介面在 P7-d。

## 二、目標架構（已決定，尚未實作）

```mermaid
flowchart TB
    U[使用者] --> WEB[平台前端] --> API[平台 API]
    API --> DB[("PostgreSQL")]
    API --> Q[("Redis / Celery")]
    Q --> AE["agent-engine（LangGraph）"]
    AE --> GW[AI Gateway] --> LLM[雲端模型]
    AE --> GIT[內部 Gitea]
    API --> RT["Metadata Runtime（含簽核引擎）"]
    RT --> APPDB[("各應用 schema／Database")]
    RT -->|事件| N8N[n8n]
    RT -.引用.-> CS["程式碼服務 container"]
```

| 決策 | 內容 | 影響 |
|---|---|---|
| [ADR-0001](adr/0001-metadata-apps-run-on-shared-runtime.md) | Metadata 應用由共用的 Metadata Runtime 讀 Application DSL 執行 | 不產生程式碼、不各自部署；發布＝切換版本指標；每個應用獨立 schema 與 DB Role |
| [ADR-0002](adr/0002-code-services-attach-to-metadata-apps.md) | DSL 做不到的部分寫成附掛的程式碼服務 | 沒有 `generation_mode`；版本同時鎖 DSL 與 image digest |
| [ADR-0003](adr/0003-one-project-one-application.md) | 一個 Project 一個 Application | `applications.project_id` unique |
| [ADR-0004](adr/0004-cloud-models-agents-never-see-production-data.md) | 雲端模型為主，Agent 不接觸正式資料 | 模型呼叫只能經 AI Gateway（遮罩、稽核、成本） |
| [ADR-0005](adr/0005-agents-defined-in-code.md) | Agent 的 prompt、工具、流程定義在程式碼 | DB 只存執行設定；沒有「建立 Agent」 |
| [ADR-0006](adr/0006-app-code-in-internal-gitea.md) | 應用程式碼放內部 Gitea | 一個應用一個 repo；build 在 Docker Sandbox；Gitea 要備份 |
| [ADR-0007](adr/0007-trunk-based-with-autopilot.md) | 平台 repo 用 trunk-based，由 autopilot 派工 | `main` 隨時可部署 |
| [ADR-0008](adr/0008-production-publish-requires-human-approval.md) | 正式發布一律人工核准，回復可自動 | 需要發布申請與稽核 |
| [ADR-0009](adr/0009-single-organization.md) | 單一公司 | 權限邊界是部門；查詢不帶 organization 條件 |
| [ADR-0010](adr/0010-project-visibility.md) | Project 只有成員與管理者可見 | 需要 `project_members` 與一致的可見性檢查 |
| [ADR-0011](adr/0011-approvals-run-in-metadata-runtime.md) | 簽核在 Metadata Runtime，n8n 只做周邊自動化 | runtime 需要事件 outbox |
| [ADR-0012](adr/0012-mvp-at-end-of-phase-3.md) | MVP 在 Phase 3 結束時驗證 | Phase 3 含簽核與 Dashboard，約 6 週 |
| [ADR-0013](adr/0013-sso-binds-to-pre-provisioned-users.md) | SSO 只認預先建立的帳號 | 首次用 email 綁定，之後比對 `tid`＋`oid` |

## 部署原則

On-Premise 放平台、資料庫、Redis、Gitea、Sandbox、應用執行環境、n8n 與日誌；雲端只提供模型 API。雲端服務不得直接連內部資料庫（規格書 4.1）。

正式環境 compose：`docker-compose.yml` ＋ `docker-compose.prod.yml`。Nginx 反向代理與 HTTPS 尚未建立。
