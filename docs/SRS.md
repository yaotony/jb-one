# 系統需求規格（SRS）

整理自規格書 v1.0 第三章等與 Phase 0 Coding Agent Master Prompt，已套用 `docs/adr/` 的修改。

## 功能需求

| 編號 | 功能需求 | 優先級 |
|---|---|---|
| FR-001 | 使用者登入及身分驗證 | P0 |
| FR-002 | Microsoft Entra ID SSO（只認預先建立的帳號，ADR-0013） | P0 |
| FR-003 | 平台帳號密碼登入 | P0 |
| FR-004 | 使用者及部門管理 | P0 |
| FR-005 | AI 對話工作區 | P0 |
| FR-006 | 建立開發專案 | P0 |
| FR-007 | 需求分析及 PRD 生成 | P0 |
| FR-008 | AI Agent 任務編排 | P0 |
| FR-009 | Metadata 功能生成（ADR-0001） | P0 |
| FR-010 | CRUD 自動生成 | P0 |
| FR-011 | 資料庫模型生成 | P0 |
| FR-012 | Git 版本管理（應用 repo 在 Gitea，ADR-0006） | P0 |
| FR-013 | Docker 隔離開發 | P0 |
| FR-014 | 自動化測試 | P0 |
| FR-015 | 測試環境部署 | P0 |
| FR-016 | 應用程式管理 | P0 |
| FR-017 | 正式環境部署（人工核准，ADR-0008） | P1 |
| FR-018 | n8n 流程整合（只做周邊自動化，ADR-0011） | P1 |
| FR-019 | 報表及 Dashboard | P1 |
| FR-020 | 自動修復及維運 | P1 |
| FR-021 | AI 知識庫 | P1 |
| FR-022 | 模型成本管理 | P1 |
| FR-023 | 多模型管理 | P2 |
| FR-024 | 多 Agent 自我優化 | P2 |

依 ADR-0012，簽核與基本 Dashboard 提前到 Phase 3。

## 非功能需求

### 效能（初期目標，上線前以壓力測試驗證）

| 項目 | 目標 |
|---|---|
| 一般 API 回應 | P95 < 500ms（不含 AI 長任務） |
| 一般頁面載入 | P95 < 3 秒 |
| AI 任務 | 非同步，進度即時推播（SSE 或 WebSocket） |
| 同時登入使用者 | 100 人 |
| 同時 AI 任務 | 10 個 |

### 可用性

可用性 99.5%、健康檢查、資料庫備份、部署回復；AI 服務失效不影響既有應用。

### 安全性

全站 HTTPS、Argon2id、OIDC、Refresh Token 輪替、API 權限驗證、AI 工具最小權限、Docker 隔離、Secret 不寫入程式碼、生成的程式碼必須掃描、稽核紀錄一般使用者不可改。目前實作狀況見 [SECURITY.md](SECURITY.md)。

### 資料治理

平台資料與應用資料隔離；送雲端模型前分類與遮罩；Agent 讀不到正式資料（ADR-0004）；個資、薪資、財務加強保護；設定保存期限；支援匯出與刪除政策。

## 技術基準

| 類別 | 技術 |
|---|---|
| 前端 | Next.js 16、React 19、TypeScript 6 strict、shadcn/ui 風格元件 |
| 後端 | Python 3.13、FastAPI、Pydantic 2、SQLAlchemy 2 async、Alembic |
| 資料 | PostgreSQL 18＋pgvector、Redis 8 |
| Agent | LangGraph 1.x、AI Gateway（Phase 2 起） |
| 非同步 | Celery＋Redis；長任務狀態存 PostgreSQL |
| 自動化 | n8n |
| 監控 | Prometheus、Grafana、Loki |
| CI／容器 | GitHub Actions、Docker Compose v2 |

實際鎖定的版本見 [PHASE_0_REPORT.md](../PHASE_0_REPORT.md)。

## 開發規範

TypeScript strict、Python type hints、Pydantic 驗證、Alembic migration、所有功能有測試、Agent 有明確輸入輸出、不直接改正式資料、Secret 不進 Git。品質標準：lint／型別檢查通過、migration 可執行、核心流程測試通過、無未處理的重大弱點、部署後健康檢查通過；核心業務邏輯覆蓋率目標 80%。

## Phase 0 需求

- `GET /health`、`/health/live`、`/health/ready`，統一回應格式、Request ID、結構化日誌。
- 八張平台資料表與冪等 seed；應用啟動不自動 migrate。
- Redis 連線管理器：ping、set、get、delete、TTL。
- 前端五個頁面、共用 layout、API client、loading／error 狀態、健康狀態卡片，不顯示假結果。
- CI：前端 install／lint／typecheck／test／build；後端 install／ruff／typecheck／pytest；compose 驗證、secret 與相依套件掃描。
- 端點與資料表細節見 [API_SPEC.md](API_SPEC.md)、[ERD.md](ERD.md)。
