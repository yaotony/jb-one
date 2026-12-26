# AI Enterprise Builder
## 企業 AI 自主應用程式生成平台
### PRD + SRS + System Architecture + Database ERD + API Specification + Development Roadmap

**文件版本：** v1.0  
**文件狀態：** 開發基準版  
**產品類型：** Enterprise AI Autonomous Application Platform  
**使用範圍：** 企業內部全體部門及員工  
**開發模式：** AI Agent Autonomous Development  
**部署架構：** Hybrid Cloud + On-Premise  
**生成架構：** Metadata-driven + AI Code Generation

---

## 已被 ADR 取代的章節

本文件是 v1.0 原稿。下列章節的內容已被 `docs/adr/` 的決定取代或修改，**實作時以 ADR 為準**，不要照本文件原文開發。未列出的章節仍然有效。

| 規格書章節 | ADR | 一句話 |
|---|---|---|
| 5.3 ERD：`PROJECTS ||--o{ APPLICATIONS`（一個 Project 多個 Application） | [ADR-0003](docs/adr/0003-one-project-one-application.md) | 改成一對一，`applications.project_id` 加 unique（該表在 Phase 3 建立） |
| 5.2 D 段 `applications.generation_mode`（metadata／code／hybrid）、6.5 生成需求範例的 `generation_mode` | [ADR-0002](docs/adr/0002-code-services-attach-to-metadata-apps.md) | 取消這個欄位；每個應用都有 DSL，是不是 hybrid 看有沒有附掛程式碼服務 |
| 2.2 M04、5.4、Phase 3（動態功能的產生方式） | [ADR-0001](docs/adr/0001-metadata-apps-run-on-shared-runtime.md) | Metadata 應用由共用 Metadata Runtime 直接讀 DSL 執行，不產生程式碼、不各自部署 |
| 4.1、4.2（Hybrid Cloud + Local LLM、LLM Gateway）；Master Prompt 的「Local LLM」 | [ADR-0004](docs/adr/0004-cloud-models-agents-never-see-production-data.md) | 第一版只用雲端模型，Agent 永遠讀不到應用正式資料；本地模型只預留 provider 介面；Gateway 統稱 AI Gateway |
| 6.6 `POST /agents`、5.2 C 段 `agents.system_prompt`／`tool_permissions` | [ADR-0005](docs/adr/0005-agents-defined-in-code.md) | 拿掉 `POST /agents`；Agent 的 prompt、工具、流程定義在程式碼，DB 只放啟用、模型、Token 預算、最大重試 |
| 4.2 Code Repository（GitLab 或 GitHub Enterprise）、`app_versions.git_commit_hash` | [ADR-0006](docs/adr/0006-app-code-in-internal-gitea.md) | 應用的程式碼服務放內部 Gitea，每個應用一個 repo；平台本身仍在 GitHub |
| 10.2 Git Branch 策略（`develop`、`feature/*`、`release/*`） | [ADR-0007](docs/adr/0007-trunk-based-with-autopilot.md) | 平台 repo 改 trunk-based：只有 `main` 與短命 issue 分支，由 autopilot 派工，CI 綠燈後 squash 合併 |
| 10.4 Full Autonomy 的「執行低風險正式部署」；2.2 M09 的正式環境部署 | [ADR-0008](docs/adr/0008-production-publish-requires-human-approval.md) | 正式環境發布一律人工核准（依變更類型由 Project Owner 或再加 IT Admin）；只有回復可自動 |
| 5.2 A 段 `organizations`、各表的 organization 歸屬（隱含多組織） | [ADR-0009](docs/adr/0009-single-organization.md) | 平台只服務一家公司，`organizations` 只 seed 一筆，權限以部門為邊界 |
| 2.1、5.2 B 段（沒有 `project_members`）；Phase 1 專案管理 | [ADR-0010](docs/adr/0010-project-visibility.md) | Project 預設只有成員與管理者看得到；Phase 1 新增 `project_members` 表與可見性檢查 |
| 2.2 M07、Phase 6「簽核流程」（n8n 執行核准的流程） | [ADR-0011](docs/adr/0011-approvals-run-in-metadata-runtime.md) | 簽核由 Metadata Runtime 的簽核引擎以狀態機執行，Phase 3 就要設計；n8n 只訂閱事件做通知、排程與外部串接 |
| 第九章 Phase 3 範圍與預計週數（第 9～12 週）、第十一章 MVP 驗證時點 | [ADR-0012](docs/adr/0012-mvp-at-end-of-phase-3.md) | Phase 3 擴大（含簽核、Dashboard、權限綁定）、約 6 週，MVP 在 Phase 3 結束時驗證；Phase 4 之後順延 |
| 5.2 A 段 `users.auth_provider`、6.2 的「帳密與 SSO 統一使用者識別」 | [ADR-0013](docs/adr/0013-sso-binds-to-pre-provisioned-users.md) | 一人一個帳號、兩種登入方式；SSO 只認預先建立的帳號，首次用 email 綁定 `external_subject`（`tid`＋`oid`）；`auth_provider` 的語意不再適用 |
| 4.2（AI Model：GPT API）、4.2 外部整合的「GPT API」、Phase 2 的 LLM Gateway | [ADR-0014](docs/adr/0014-anthropic-primary-model-provider.md) | 第一版 AI Gateway 以 Anthropic Claude 為主要供應商（預設 `claude-sonnet-5-5`，深度推理的 Agent 可設 `claude-opus-5-5`）；OpenAI 與本地模型只保留 provider 介面與未實作的佔位；`agents.model_provider` 第一版只有 `anthropic`；成本以 Anthropic 價格表計算，價格放設定 |
| 4.2（Vector Search：pgvector）、5.2 G 段 `knowledge_chunks.embedding`、Phase 6 知識庫（規格書沒有指定 embedding 供應商） | [ADR-0018](docs/adr/0018-embedding-provider.md) | embedding 一律經 AI Gateway 的 `embed()`（先遮罩、只送遮罩後文字、寫 `llm_calls`），第一版用 Voyage AI（`voyage-3.5`、1024 維）；OpenAI 只有骨架、本地 embedding 不做；向量維度寫死在 migration |
| 2.2 M07（n8n 負責執行核准的自動化流程）、5.2 F 段 `workflows`、6.8 `/applications/{id}/workflows`、Phase 6 | [ADR-0019](docs/adr/0019-n8n-as-controlled-executor.md) | n8n 只是受控執行器：流程定義由平台保管並為唯一真實來源（啟用時覆寫）、事件只由平台 outbox 送出、每條流程獨立 webhook、不保存業務狀態、不碰憑證、停用以平台為準；表名與 API 改為 `automation_flows`、`/automation-flows`（見 GLOSSARY「自動化流程」） |

已實作部分（Phase 0～4、Phase 6 不依賴 Phase 3 的部分、Phase 7）與這張表的對應見 `docs/ARCHITECTURE.md`、`docs/ERD.md`、`docs/API_SPEC.md`、`docs/AGENTS_CATALOG.md`。

---

# 第一章、產品概述（Product Overview）

## 1.1 產品願景

建立一個企業級 AI 自主應用程式生成平台，讓企業內任何使用者都能透過自然語言描述需求，由 AI 自動完成：

1. 需求分析及規格建立。
2. 系統架構設計。
3. 資料庫及資料模型設計。
4. UI/UX 操作介面生成。
5. 前端及後端程式開發。
6. 工作流程及簽核設計。
7. API 與外部系統整合。
8. 自動化測試及錯誤修正。
9. 自動建置及部署。
10. 系統監控及後續維護。

最終目標是讓不具備程式開發能力的使用者，也能建立符合企業需求的應用程式。

## 1.2 核心產品定位

本產品不是一般聊天機器人，也不是單純的 AI Coding 工具。

而是由 AI Agent 自主執行完整軟體開發生命週期的企業平台。

核心運作方式：

使用者提出需求 → AI 分析 → AI 設計 → AI 開發 → AI 測試 → AI 部署 → AI 維護。

## 1.3 核心設計原則

| 原則 | 說明 |
|---|---|
| AI First | 所有功能優先考慮 AI 自動化 |
| Natural Language | 使用者以自然語言操作 |
| Modular Architecture | 各功能模組獨立管理 |
| Hybrid Generation | Metadata 與程式碼混合生成 |
| Reusable Engine | 共用生成引擎，避免重複開發 |
| Autonomous | AI 能自行完成低風險工作 |
| Secure by Design | 開發及部署過程內建資安控制 |
| Version Control | 所有產出均可追蹤及回復 |
| Extensible | 支援未來增加模型及 Agent |

---

# 第二章、產品需求文件（PRD）

## 2.1 使用者角色

| 角色 | 權限及職責 |
|---|---|
| System Admin | 平台最高管理者 |
| IT Admin | 技術、部署、模型及整合管理 |
| Department Admin | 部門使用者及應用管理 |
| Project Owner | 專案及功能需求管理 |
| Developer | 開發專案管理及程式檢視 |
| General User | 提出需求及使用應用程式 |
| Auditor | 查看稽核、部署及操作紀錄 |

## 2.2 產品核心模組

### M01：AI 開發工作區

功能：

- 自然語言對話。
- 語音需求輸入。
- 文件上傳。
- 圖片及表格解析。
- 建立新應用程式。
- 修改既有應用程式。
- 查詢 AI 執行進度。
- 查看生成結果。
- 對話式修改功能。
- 保存對話及專案上下文。

使用範例：

「幫我建立一套教育訓練管理系統。」

AI 自動辨識這是一個新專案，進入需求分析程序。

### M02：AI 需求分析中心

功能：

- 自動解析使用者需求。
- 自動辨識功能模組。
- 自動識別使用者角色。
- 自動建立業務流程。
- 自動產生 PRD。
- 自動產生 SRS。
- 自動找出需求缺漏。
- 自動識別需求衝突。
- 建立需求與測試案例的追蹤關係。

輸出文件：

- PRD.md
- SRS.md
- USER_STORIES.md
- ACCEPTANCE_CRITERIA.md
- BUSINESS_RULES.md

### M03：AI Agent 管理中心

提供多 Agent 管理與執行。

第一版 Agent：

| Agent ID | Agent 名稱 | 工作 |
|---|---|---|
| A01 | Orchestrator | 任務總控及協調 |
| A02 | Requirement Agent | 需求分析 |
| A03 | Architect Agent | 系統架構 |
| A04 | UI Agent | 介面設計 |
| A05 | Database Agent | 資料庫設計 |
| A06 | Backend Agent | 後端開發 |
| A07 | Frontend Agent | 前端開發 |
| A08 | Workflow Agent | 流程自動化 |
| A09 | QA Agent | 自動測試 |
| A10 | Security Agent | 資安檢查 |
| A11 | DevOps Agent | 建置及部署 |
| A12 | Maintenance Agent | 維運及修復 |

Agent 必須具有：

- 獨立工作角色。
- 任務輸入及輸出定義。
- 模型設定。
- 工具使用權限。
- 執行紀錄。
- 錯誤處理。
- 重試機制。
- Token 及成本統計。

### M04：Metadata 功能生成引擎

支援：

1. 動態表單。
2. 動態列表。
3. 動態查詢。
4. 動態欄位。
5. 動態驗證規則。
6. 動態選單。
7. 動態 Dashboard。
8. 動態權限。
9. 動態簽核流程。
10. 動態報表。

生成結果使用 JSON Schema 及平台自訂的 Application DSL。

所有 DSL 必須經過 Schema 驗證，不允許直接執行任意 JSON 或程式碼。

### M05：AI 程式碼生成引擎

支援：

- React / Next.js 前端。
- Python / FastAPI 後端。
- PostgreSQL 資料庫。
- REST API。
- 外部 API 整合。
- 商業邏輯。
- 自訂 UI 元件。
- 獨立 Web Application。

程式碼生成必須具備：

- 專案模板。
- 程式碼格式檢查。
- 型別檢查。
- 單元測試。
- 整合測試。
- 程式碼版本控制。
- 變更差異比較。
- 回復前一版本。

### M06：資料庫管理中心

功能：

- 自動產生資料模型。
- 自動建立資料表。
- 欄位型別管理。
- 關聯管理。
- Index 管理。
- Migration 版本管理。
- Schema 比較。
- 資料庫備份。
- 資料庫還原。

禁止 AI 在正式環境直接執行未經審查的 DROP、TRUNCATE 或大規模資料異動。

### M07：Workflow 流程引擎

功能：

- 簽核流程。
- 多層級簽核。
- 條件判斷。
- 平行簽核。
- 退回及補件。
- Email 通知。
- Teams 通知。
- 定時任務。
- Webhook。
- 外部系統串接。

第一版整合 n8n，平台負責工作流程定義及權限控管，n8n 負責執行核准的自動化流程。

### M08：QA 自動測試中心

測試種類：

- Unit Test。
- Integration Test。
- API Test。
- UI Test。
- E2E Test。
- Permission Test。
- Security Test。
- Regression Test。

建議工具：

- pytest。
- Vitest。
- Playwright。
- Ruff。
- mypy。
- Semgrep。
- Trivy。

測試不通過時，回傳錯誤內容給相關 Agent 修正，並重新執行測試。

必須設定最大修正次數及 Token 預算，避免無限循環。

### M09：部署管理中心

功能：

- 自動 Build。
- Docker Image 建置。
- 測試環境部署。
- 正式環境部署。
- 健康檢查。
- 版本管理。
- Rollback。
- 部署日誌。
- 服務狀態監控。

### M10：企業應用程式中心

所有 AI 生成的應用程式統一管理。

應用程式資訊：

- App ID。
- 應用程式名稱。
- 所屬部門。
- 建立者。
- 專案負責人。
- 應用程式類型。
- 目前版本。
- 部署環境。
- 使用狀態。
- 建立時間。
- 最後更新時間。

### M11：權限及安全管理

支援：

- Microsoft Entra ID SSO。
- 平台帳號密碼。
- RBAC。
- ABAC。
- 部門權限。
- 應用程式權限。
- 資料列權限。
- API 權限。
- 操作稽核。
- AI 工具使用權限。

### M12：AI 維運中心

功能：

- 服務健康檢查。
- Agent 異常監控。
- API 錯誤監控。
- 系統日誌。
- 資料庫效能監控。
- AI 自動診斷。
- 低風險自動修復。
- 部署異常回復。
- 維運報告。

---

# 第三章、系統需求規格（SRS）

## 3.1 功能需求

| 編號 | 功能需求 | 優先級 |
|---|---|---|
| FR-001 | 使用者登入及身分驗證 | P0 |
| FR-002 | Microsoft Entra ID SSO | P0 |
| FR-003 | 平台帳號密碼登入 | P0 |
| FR-004 | 使用者及部門管理 | P0 |
| FR-005 | AI 對話工作區 | P0 |
| FR-006 | 建立開發專案 | P0 |
| FR-007 | 需求分析及 PRD 生成 | P0 |
| FR-008 | AI Agent 任務編排 | P0 |
| FR-009 | Metadata 功能生成 | P0 |
| FR-010 | CRUD 自動生成 | P0 |
| FR-011 | 資料庫模型生成 | P0 |
| FR-012 | Git 版本管理 | P0 |
| FR-013 | Docker 隔離開發 | P0 |
| FR-014 | 自動化測試 | P0 |
| FR-015 | 測試環境部署 | P0 |
| FR-016 | 應用程式管理 | P0 |
| FR-017 | 正式環境部署 | P1 |
| FR-018 | n8n 流程整合 | P1 |
| FR-019 | 報表及 Dashboard | P1 |
| FR-020 | 自動修復及維運 | P1 |
| FR-021 | AI 知識庫 | P1 |
| FR-022 | 模型成本管理 | P1 |
| FR-023 | 多模型管理 | P2 |
| FR-024 | 多 Agent 自我優化 | P2 |

## 3.2 非功能需求

### 效能

| 項目 | 目標 |
|---|---|
| 一般 API 回應 | P95 小於 500ms（不含 AI 長任務） |
| 一般頁面載入 | P95 小於 3 秒 |
| AI 任務 | 非同步執行 |
| 任務進度 | 即時推播 |
| 同時登入使用者 | 初期 100 人 |
| 同時 AI 任務 | 初期 10 個 |

上述數值為初期設計容量目標，正式上線前必須透過壓力測試驗證。

### 可用性

- 初期目標可用性 99.5%。
- 必須具備健康檢查。
- 必須具備資料庫備份。
- 必須具備部署回復。
- AI 服務失效時不得影響既有應用程式正常運作。

### 安全性

- 全站 HTTPS。
- 密碼採用 Argon2id 等安全雜湊方式。
- SSO 使用 OIDC。
- Refresh Token 安全保存及輪替。
- API 使用者權限驗證。
- AI 工具最小權限。
- Docker 隔離執行。
- Secret 不得寫入程式碼。
- AI 生成程式碼必須掃描。
- 稽核紀錄不可由一般使用者修改。

### 資料治理

- 平台資料與應用程式資料隔離。
- 敏感資料不得任意傳送至雲端模型。
- 外部 AI API 傳輸前執行資料分類及遮罩。
- 個資、薪資、財務資料採取更高等級保護。
- 設定資料保存期限。
- 支援資料匯出及刪除政策。

---

# 第四章、系統技術架構（System Architecture）

## 4.1 Hybrid 混合式部署

採用內部系統與雲端 AI 服務分工。

### 公司內部環境 On-Premise

負責：

- 使用者登入。
- 平台前端。
- 核心後端 API。
- PostgreSQL。
- Redis。
- Git Repository。
- Docker Sandbox。
- 應用程式執行環境。
- n8n。
- 監控及日誌。
- 企業知識庫。

### 雲端環境 Cloud

負責：

- GPT API。
- 其他 AI 模型 API。
- 雲端 AI 推論服務。
- 必要的外部 AI 服務。

### 混合式架構原則

1. 公司核心資料預設留在內部。
2. 雲端模型只取得完成任務所需的最少資訊。
3. 對外傳輸前執行敏感資料遮罩。
4. 模型 API 必須經過統一 AI Gateway。
5. 雲端 AI 不得直接連接公司內部資料庫。
6. 內部系統透過受控 API 進行資料交換。
7. 內部網路可限制為僅允許主動對外 HTTPS 連線，不開放任意外部入站。

## 4.2 技術選型

| 類別 | 技術 | 用途 |
|---|---|---|
| Frontend | Next.js + React + TypeScript | 使用者介面 |
| UI | shadcn/ui | UI 元件 |
| Backend | Python + FastAPI | 核心 API |
| AI Agent | LangGraph | Agent 工作流程 |
| AI Model | GPT API / 其他 LLM | 模型服務 |
| AI Gateway | 自建統一模型介面 | 模型路由及成本管理 |
| Database | PostgreSQL | 核心資料 |
| Vector Search | pgvector | 知識檢索 |
| Cache | Redis | 快取及任務狀態 |
| Queue | Celery + Redis | 非同步任務 |
| Workflow | n8n | 流程自動化 |
| Code Repository | GitLab 或 GitHub Enterprise | 程式碼管理 |
| Runtime | Docker | 執行隔離 |
| CI/CD | GitLab CI 或 GitHub Actions | 自動部署 |
| Reverse Proxy | Nginx | 流量及 HTTPS |
| Monitoring | Prometheus + Grafana | 監控 |
| Logging | Loki | 日誌 |

### 技術選型補充

第一版不建議同時導入多套重疊的 Agent 框架或任務佇列。

建議採用：

- LangGraph：Agent 流程及狀態管理。
- Celery：一般背景任務。
- PostgreSQL：任務及業務資料持久化。
- Redis：短期快取及佇列支援。

長期執行任務的狀態必須保存在 PostgreSQL，不得只依賴 Redis。

## 4.3 AI Agent 開發流程

```text
User Request
    |
    v
Orchestrator Agent
    |
    +-- Requirement Agent
    |
    +-- Architect Agent
    |
    +-- Database Agent
    |
    +-- UI Agent
    |
    +-- Backend Agent
    |
    +-- Frontend Agent
    |
    +-- Workflow Agent
    |
    v
Integration
    |
    v
QA Agent
    |
    +-- Test Failed
    |       |
    |       v
    |   Fix Agent
    |       |
    |       +----> Retest
    |
    v
Security Agent
    |
    v
Build Pipeline
    |
    v
Docker Deployment
    |
    v
Health Check
    |
    v
Production Application
```

### Agent 執行規則

每個 Agent 必須：

1. 接收明確任務。
2. 接收必要上下文。
3. 僅使用授權工具。
4. 產生結構化輸出。
5. 保存執行紀錄。
6. 回報執行結果。
7. 失敗時提供錯誤原因。
8. 不得任意修改其他 Agent 的成果。

Orchestrator 必須具備：

- 任務分派。
- 執行順序。
- 任務相依性。
- 失敗重試。
- Timeout。
- Token 預算。
- 最大執行次數。
- 任務取消。
- 人工接管。

---

# 第五章、資料庫 ERD 與資料表設計

## 5.1 資料庫設計原則

平台資料庫採 PostgreSQL。

所有主要業務資料應具備：

- UUID Primary Key。
- created_at。
- updated_at。
- created_by。
- status。
- 必要時 deleted_at。

核心資料表分為：

A. 使用者與權限  
B. 專案與需求  
C. Agent 與任務  
D. 應用程式與版本  
E. 資料模型與頁面  
F. 工作流程  
G. 測試與部署  
H. 知識庫與稽核  

## 5.2 核心資料表

### A. 使用者與權限

**organizations**

- id UUID PK
- name VARCHAR(150)
- code VARCHAR(50)
- status VARCHAR(20)

**departments**

- id UUID PK
- organization_id UUID FK
- parent_id UUID FK NULL
- name VARCHAR(150)
- code VARCHAR(50)

**users**

- id UUID PK
- employee_no VARCHAR(50)
- username VARCHAR(100)
- email VARCHAR(255)
- password_hash VARCHAR(255) NULL
- auth_provider VARCHAR(30)
- external_subject VARCHAR(255) NULL
- department_id UUID FK
- status VARCHAR(20)
- last_login_at TIMESTAMP

**roles**

- id UUID PK
- name VARCHAR(100)
- code VARCHAR(50)

**permissions**

- id UUID PK
- code VARCHAR(100)
- description TEXT

**user_roles**

- user_id UUID FK
- role_id UUID FK

**role_permissions**

- role_id UUID FK
- permission_id UUID FK

### B. 專案與需求

**projects**

- id UUID PK
- name VARCHAR(200)
- description TEXT
- owner_id UUID FK
- department_id UUID FK
- status VARCHAR(30)
- created_at TIMESTAMP

**requirements**

- id UUID PK
- project_id UUID FK
- title VARCHAR(255)
- content TEXT
- requirement_type VARCHAR(30)
- priority VARCHAR(20)
- status VARCHAR(30)
- version INTEGER

**specifications**

- id UUID PK
- project_id UUID FK
- requirement_id UUID FK
- document_type VARCHAR(30)
- content JSONB
- version INTEGER
- created_at TIMESTAMP

### C. AI Agent 與任務

**agents**

- id UUID PK
- code VARCHAR(50)
- name VARCHAR(100)
- agent_type VARCHAR(50)
- model_provider VARCHAR(50)
- model_name VARCHAR(100)
- system_prompt TEXT
- tool_permissions JSONB
- status VARCHAR(20)

**agent_tasks**

- id UUID PK
- project_id UUID FK
- agent_id UUID FK
- parent_task_id UUID FK NULL
- task_type VARCHAR(50)
- input JSONB
- output JSONB
- status VARCHAR(30)
- retry_count INTEGER
- max_retries INTEGER
- started_at TIMESTAMP
- completed_at TIMESTAMP

**agent_executions**

- id UUID PK
- task_id UUID FK
- model_name VARCHAR(100)
- token_input INTEGER
- token_output INTEGER
- cost DECIMAL(12,6)
- execution_log JSONB
- status VARCHAR(30)

### D. 應用程式與版本

**applications**

- id UUID PK
- project_id UUID FK
- name VARCHAR(200)
- code VARCHAR(100)
- app_type VARCHAR(30)
- generation_mode VARCHAR(30)
- status VARCHAR(30)
- current_version_id UUID NULL
- owner_id UUID FK

**app_versions**

- id UUID PK
- application_id UUID FK
- version VARCHAR(30)
- git_commit_hash VARCHAR(100)
- metadata_schema JSONB
- release_notes TEXT
- status VARCHAR(30)
- created_at TIMESTAMP

**app_environments**

- id UUID PK
- application_id UUID FK
- environment VARCHAR(30)
- deployment_url TEXT
- container_image TEXT
- status VARCHAR(30)

### E. 功能模型

**data_models**

- id UUID PK
- application_id UUID FK
- model_name VARCHAR(100)
- schema_definition JSONB
- version INTEGER

**pages**

- id UUID PK
- application_id UUID FK
- page_name VARCHAR(100)
- route VARCHAR(255)
- page_schema JSONB
- version INTEGER

**api_definitions**

- id UUID PK
- application_id UUID FK
- method VARCHAR(10)
- endpoint VARCHAR(255)
- request_schema JSONB
- response_schema JSONB
- permission_code VARCHAR(100)

**workflows**

- id UUID PK
- application_id UUID FK
- name VARCHAR(150)
- workflow_definition JSONB
- version INTEGER
- status VARCHAR(30)

### F. 測試與部署

**test_cases**

- id UUID PK
- application_id UUID FK
- test_type VARCHAR(30)
- name VARCHAR(200)
- test_definition JSONB

**test_results**

- id UUID PK
- test_case_id UUID FK
- execution_id UUID
- result VARCHAR(30)
- error_message TEXT
- executed_at TIMESTAMP

**deployments**

- id UUID PK
- application_id UUID FK
- app_version_id UUID FK
- environment VARCHAR(30)
- deployment_status VARCHAR(30)
- image_digest VARCHAR(255)
- deployed_at TIMESTAMP
- rollback_from UUID NULL

### G. 知識庫與稽核

**knowledge_documents**

- id UUID PK
- title VARCHAR(255)
- file_path TEXT
- department_id UUID FK NULL
- classification VARCHAR(30)
- status VARCHAR(30)

**knowledge_chunks**

- id UUID PK
- document_id UUID FK
- content TEXT
- embedding VECTOR
- metadata JSONB

**audit_logs**

- id UUID PK
- user_id UUID NULL
- action VARCHAR(100)
- resource_type VARCHAR(100)
- resource_id UUID NULL
- ip_address INET
- details JSONB
- created_at TIMESTAMP

## 5.3 ERD 關聯

```mermaid
erDiagram
    ORGANIZATIONS ||--o{ DEPARTMENTS : contains
    DEPARTMENTS ||--o{ USERS : employs
    USERS ||--o{ USER_ROLES : assigned
    ROLES ||--o{ USER_ROLES : contains
    ROLES ||--o{ ROLE_PERMISSIONS : grants
    PERMISSIONS ||--o{ ROLE_PERMISSIONS : defines

    USERS ||--o{ PROJECTS : owns
    PROJECTS ||--o{ REQUIREMENTS : contains
    PROJECTS ||--o{ APPLICATIONS : creates
    REQUIREMENTS ||--o{ SPECIFICATIONS : generates

    PROJECTS ||--o{ AGENT_TASKS : runs
    AGENTS ||--o{ AGENT_TASKS : executes
    AGENT_TASKS ||--o{ AGENT_EXECUTIONS : records

    APPLICATIONS ||--o{ APP_VERSIONS : versions
    APPLICATIONS ||--o{ DATA_MODELS : defines
    APPLICATIONS ||--o{ PAGES : generates
    APPLICATIONS ||--o{ API_DEFINITIONS : exposes
    APPLICATIONS ||--o{ WORKFLOWS : contains
    APPLICATIONS ||--o{ TEST_CASES : tests
    APPLICATIONS ||--o{ DEPLOYMENTS : deploys

    TEST_CASES ||--o{ TEST_RESULTS : produces
    KNOWLEDGE_DOCUMENTS ||--o{ KNOWLEDGE_CHUNKS : contains
    USERS ||--o{ AUDIT_LOGS : performs
```

## 5.4 多應用資料隔離

不得讓不同生成應用程式共用未受限制的資料表。

第一版建議：

- 平台資料：platform schema。
- 一般應用：獨立 PostgreSQL schema。
- 高敏感應用：獨立 Database。
- 應用程式存取採獨立 DB Role。
- PostgreSQL Row Level Security 用於需要列級隔離的資料。
- 應用程式不得使用平台最高權限資料庫帳號。

所有資料庫 Migration 必須有版本紀錄、執行前備份策略及失敗回復方案。

---

# 第六章、API 規格（REST API Specification）

## 6.1 API 基本規範

Base URL：

`/api/v1`

格式：

- Request：JSON。
- Response：JSON。
- Authentication：Bearer Token。
- API Version：v1。
- 時間格式：ISO 8601 UTC。
- ID：UUID。
- 分頁：page、page_size。
- 錯誤回應：統一格式。

標準成功回應：

```json
{
  "success": true,
  "data": {},
  "meta": {}
}
```

標準錯誤回應：

```json
{
  "success": false,
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Invalid request",
    "details": []
  }
}
```

## 6.2 Authentication API

| Method | Endpoint | 功能 |
|---|---|---|
| POST | /auth/login | 平台帳號登入 |
| POST | /auth/logout | 登出 |
| POST | /auth/refresh | 更新 Token |
| GET | /auth/me | 查詢目前使用者 |
| GET | /auth/sso/login | 啟動 Entra ID 登入 |
| GET | /auth/sso/callback | SSO 回呼 |
| POST | /auth/change-password | 修改密碼 |

SSO 必須採 OIDC Authorization Code Flow + PKCE，並驗證 issuer、audience、state、nonce。

平台帳密及 SSO 帳號應採統一使用者識別，避免同一員工產生兩個帳號。

## 6.3 User API

| Method | Endpoint | 功能 |
|---|---|---|
| GET | /users | 使用者列表 |
| POST | /users | 建立使用者 |
| GET | /users/{id} | 使用者明細 |
| PATCH | /users/{id} | 修改使用者 |
| GET | /departments | 部門列表 |
| GET | /roles | 角色列表 |
| POST | /roles | 建立角色 |
| POST | /roles/{id}/permissions | 設定權限 |

## 6.4 Project API

| Method | Endpoint | 功能 |
|---|---|---|
| GET | /projects | 專案列表 |
| POST | /projects | 建立專案 |
| GET | /projects/{id} | 專案明細 |
| PATCH | /projects/{id} | 修改專案 |
| DELETE | /projects/{id} | 封存專案 |
| GET | /projects/{id}/requirements | 查詢需求 |
| POST | /projects/{id}/requirements | 新增需求 |

## 6.5 AI Generation API

| Method | Endpoint | 功能 |
|---|---|---|
| POST | /ai/generate | 提出生成需求 |
| POST | /ai/analyze | 需求分析 |
| POST | /ai/specifications | 生成規格 |
| POST | /ai/tasks | 建立 AI 任務 |
| GET | /ai/tasks/{id} | 查詢任務狀態 |
| POST | /ai/tasks/{id}/cancel | 取消任務 |
| GET | /ai/tasks/{id}/logs | 查看執行紀錄 |
| POST | /ai/tasks/{id}/retry | 重新執行 |

生成需求範例：

```json
{
  "project_id": "UUID",
  "request": "建立員工請假管理系統",
  "generation_mode": "hybrid",
  "target_environment": "development",
  "attachments": [],
  "context": {}
}
```

回應：

```json
{
  "success": true,
  "data": {
    "task_id": "UUID",
    "status": "queued",
    "estimated_steps": [
      "requirement_analysis",
      "architecture_design",
      "database_design",
      "ui_generation",
      "backend_generation",
      "testing"
    ]
  }
}
```

任務執行必須使用非同步模式。

前端使用 SSE 或 WebSocket 接收任務進度。

## 6.6 Agent API

| Method | Endpoint | 功能 |
|---|---|---|
| GET | /agents | Agent 列表 |
| POST | /agents | 建立 Agent |
| PATCH | /agents/{id} | 修改 Agent |
| GET | /agents/{id}/tasks | Agent 工作紀錄 |
| POST | /agents/{id}/enable | 啟用 |
| POST | /agents/{id}/disable | 停用 |

## 6.7 Application API

| Method | Endpoint | 功能 |
|---|---|---|
| GET | /applications | 應用程式列表 |
| POST | /applications | 建立應用程式 |
| GET | /applications/{id} | 應用程式明細 |
| PATCH | /applications/{id} | 修改應用程式 |
| GET | /applications/{id}/versions | 版本列表 |
| POST | /applications/{id}/generate | 產生功能 |
| POST | /applications/{id}/preview | 預覽功能 |
| POST | /applications/{id}/publish | 發布應用程式 |
| POST | /applications/{id}/rollback | 回復版本 |

## 6.8 Metadata API

| Method | Endpoint | 功能 |
|---|---|---|
| GET | /applications/{id}/pages | 頁面列表 |
| POST | /applications/{id}/pages | 新增頁面 |
| PATCH | /pages/{id} | 修改頁面 |
| GET | /applications/{id}/data-models | 資料模型 |
| POST | /applications/{id}/data-models | 建立資料模型 |
| GET | /applications/{id}/workflows | 流程列表 |
| POST | /applications/{id}/workflows | 建立流程 |

## 6.9 Testing API

| Method | Endpoint | 功能 |
|---|---|---|
| POST | /applications/{id}/tests/run | 執行測試 |
| GET | /applications/{id}/tests | 測試列表 |
| GET | /tests/{id}/results | 測試結果 |
| POST | /tests/{id}/retry | 重新測試 |

## 6.10 Deployment API

| Method | Endpoint | 功能 |
|---|---|---|
| POST | /deployments | 建立部署 |
| GET | /deployments | 部署列表 |
| GET | /deployments/{id} | 部署狀態 |
| POST | /deployments/{id}/rollback | 回復部署 |
| GET | /deployments/{id}/logs | 部署日誌 |

## 6.11 API 共通規範

所有 API 必須具備：

- Pydantic Request Validation。
- 權限檢查。
- 統一錯誤處理。
- Request ID。
- 操作稽核。
- Rate Limiting。
- OpenAPI 文件。
- 必要的 Idempotency Key。
- 分頁及排序。
- 輸入及輸出資料驗證。

---

# 第七章、前端介面規劃（UI/UX）

## 7.1 主要選單

```text
AI Enterprise Builder
│
├── Dashboard
│
├── AI 開發工作區
│   ├── 新增需求
│   ├── AI 對話
│   ├── 文件上傳
│   └── 任務進度
│
├── 專案管理
│   ├── 專案列表
│   ├── 需求管理
│   ├── 系統規格
│   └── 專案版本
│
├── AI Agent 中心
│   ├── Agent 管理
│   ├── 任務管理
│   ├── 執行日誌
│   └── 模型管理
│
├── 應用程式中心
│   ├── 全部應用
│   ├── 我的應用
│   ├── 預覽應用
│   └── 發布管理
│
├── 自動化中心
│   ├── 工作流程
│   ├── 簽核管理
│   ├── 排程管理
│   └── API 整合
│
├── QA 測試中心
│   ├── 測試計畫
│   ├── 測試結果
│   └── 錯誤修復
│
├── DevOps 中心
│   ├── 部署管理
│   ├── 版本管理
│   ├── Docker 管理
│   └── Rollback
│
├── 維運中心
│   ├── 系統監控
│   ├── 異常紀錄
│   └── 維運報告
│
└── 系統管理
    ├── 使用者管理
    ├── 部門管理
    ├── 角色權限
    ├── AI 模型設定
    ├── 知識庫
    └── 操作稽核
```

## 7.2 Dashboard

應顯示：

- 應用程式總數。
- 開發中專案。
- AI 執行任務。
- 成功生成數量。
- 測試通過率。
- 部署成功率。
- 系統異常。
- AI 模型使用成本。

## 7.3 AI 開發工作區

主要畫面分成三區：

左側：專案及對話紀錄。

中間：AI 對話及需求輸入。

右側：AI 開發進度及產出文件。

AI 執行時顯示：

1. 需求分析。
2. 架構設計。
3. 資料庫設計。
4. UI 生成。
5. 後端開發。
6. 前端開發。
7. 自動測試。
8. 安全檢查。
9. 部署。

使用者可以即時查看各 Agent 執行狀態。

---

# 第八章、專案目錄結構

採 Monorepo 架構，第一版集中管理平台前端、後端、Agent、生成引擎及部署設定。

```text
ai-enterprise-builder/
│
├── apps/
│   ├── web/
│   │   ├── app/
│   │   ├── components/
│   │   ├── features/
│   │   ├── hooks/
│   │   ├── lib/
│   │   └── types/
│   │
│   ├── api/
│   │   ├── app/
│   │   │   ├── api/
│   │   │   │   └── v1/
│   │   │   ├── core/
│   │   │   ├── models/
│   │   │   ├── schemas/
│   │   │   ├── services/
│   │   │   ├── repositories/
│   │   │   ├── middleware/
│   │   │   └── main.py
│   │   └── tests/
│   │
│   ├── agent-engine/
│   │   ├── agents/
│   │   ├── orchestrator/
│   │   ├── graphs/
│   │   ├── tools/
│   │   ├── prompts/
│   │   ├── memory/
│   │   └── tests/
│   │
│   ├── generator/
│   │   ├── metadata/
│   │   ├── code/
│   │   ├── templates/
│   │   ├── schema/
│   │   ├── validators/
│   │   └── tests/
│   │
│   ├── runtime/
│   │   ├── sandbox/
│   │   ├── application-runner/
│   │   └── health-check/
│   │
│   └── worker/
│       ├── tasks/
│       ├── queues/
│       └── scheduler/
│
├── packages/
│   ├── shared-types/
│   ├── ui-components/
│   ├── application-dsl/
│   ├── api-client/
│   └── config/
│
├── database/
│   ├── migrations/
│   ├── seeds/
│   ├── schemas/
│   └── init/
│
├── integrations/
│   ├── entra-id/
│   ├── n8n/
│   ├── git/
│   ├── llm/
│   └── storage/
│
├── infrastructure/
│   ├── docker/
│   ├── nginx/
│   ├── monitoring/
│   ├── ci-cd/
│   └── deployment/
│
├── docs/
│   ├── PRD.md
│   ├── SRS.md
│   ├── ARCHITECTURE.md
│   ├── ERD.md
│   ├── API_SPEC.md
│   ├── SECURITY.md
│   ├── DEVELOPMENT.md
│   └── AGENT_RULES.md
│
├── scripts/
├── tests/
├── .env.example
├── .gitignore
├── docker-compose.yml
├── Makefile
└── README.md
```

## 8.1 開發規範

- 前端使用 TypeScript Strict Mode。
- 後端使用 Python Type Hints。
- API 使用 Pydantic 驗證。
- DB Migration 使用 Alembic。
- 程式碼使用 Git 管理。
- 所有功能必須有測試。
- 所有 Agent 必須有明確輸入輸出規格。
- 不允許直接修改正式資料。
- 不允許將 Secret 提交至 Git。
- 不允許 AI 未經驗證修改平台核心權限。

---

# 第九章、分階段開發任務（Development Roadmap）

預計開發期間：24～28 週。

## Phase 0：開發環境及基礎設施

預計：第 1～2 週。

任務：

- [ ] 建立 Git Repository。
- [ ] 建立 Monorepo。
- [ ] 建立 Docker 開發環境。
- [ ] 建立 PostgreSQL。
- [ ] 建立 Redis。
- [ ] 建立 FastAPI。
- [ ] 建立 Next.js。
- [ ] 建立 Alembic。
- [ ] 建立 CI Pipeline。
- [ ] 建立環境變數設定。
- [ ] 建立開發文件。

驗收：

- 前後端可以正常啟動。
- 資料庫可以連線。
- Migration 可以執行。
- CI 可以自動執行基本測試。

## Phase 1：平台核心及權限系統

預計：第 3～5 週。

任務：

- [ ] 使用者管理。
- [ ] 部門管理。
- [ ] 角色管理。
- [ ] RBAC。
- [ ] 平台帳密登入。
- [ ] Entra ID OIDC SSO。
- [ ] Token 管理。
- [ ] Audit Log。
- [ ] Dashboard。
- [ ] 專案管理。

驗收：

- 兩種登入方式皆可正常使用。
- 同一使用者身分可以正確整合。
- 權限驗證有效。
- 不同部門資料受到隔離。

## Phase 2：AI 工作區及需求分析

預計：第 6～8 週。

任務：

- [ ] AI 對話介面。
- [ ] LLM Gateway。
- [ ] 文件上傳。
- [ ] 需求解析 Agent。
- [ ] PRD 生成。
- [ ] SRS 生成。
- [ ] 任務管理。
- [ ] SSE 進度推播。
- [ ] Agent 執行日誌。
- [ ] 專案上下文管理。

驗收：

輸入「建立設備管理系統」，可以自動產生一份完整需求規格及功能拆解。

## Phase 3：Metadata 功能生成引擎

預計：第 9～12 週。

任務：

- [ ] Application DSL。
- [ ] JSON Schema 驗證。
- [ ] 動態表單引擎。
- [ ] 動態列表引擎。
- [ ] CRUD 生成。
- [ ] 查詢功能。
- [ ] 資料庫模型生成。
- [ ] 頁面生成。
- [ ] 權限綁定。
- [ ] 預覽模式。

驗收：

使用者輸入簡單管理系統需求，可以生成真正可新增、查詢、修改、刪除資料的應用程式。

## Phase 4：AI Code Generation

預計：第 13～16 週。

任務：

- [ ] Architect Agent。
- [ ] Database Agent。
- [ ] Frontend Agent。
- [ ] Backend Agent。
- [ ] Code Generator。
- [ ] Git 整合。
- [ ] Docker Sandbox。
- [ ] 自動產生 API。
- [ ] 程式碼品質檢查。
- [ ] 版本差異比較。

驗收：

可以針對 Metadata 無法處理的複雜需求，自動產生前後端程式並在隔離環境執行。

## Phase 5：QA 及自動部署

預計：第 17～20 週。

任務：

- [ ] QA Agent。
- [ ] Unit Test。
- [ ] Integration Test。
- [ ] Playwright。
- [ ] Security Scan。
- [ ] 自動錯誤分析。
- [ ] 自動修正。
- [ ] CI/CD。
- [ ] 測試環境部署。
- [ ] 正式環境部署。
- [ ] Rollback。

驗收：

AI 能自動完成程式生成、測試、修正、建置及部署。

## Phase 6：企業自動化整合

預計：第 21～24 週。

任務：

- [ ] n8n 整合。
- [ ] Workflow Agent。
- [ ] 簽核流程。
- [ ] Email 通知。
- [ ] Teams 整合。
- [ ] API 管理。
- [ ] 外部系統整合。
- [ ] 報表生成。
- [ ] 知識庫。
- [ ] 文件檢索。

驗收：

AI 可以建立一套包含表單、簽核、通知、統計報表的企業管理系統。

## Phase 7：自主維運及正式上線

預計：第 25～28 週。

任務：

- [ ] Maintenance Agent。
- [ ] Prometheus。
- [ ] Grafana。
- [ ] Loki。
- [ ] 異常偵測。
- [ ] 低風險自動修復。
- [ ] 自動回復。
- [ ] 權限及資安檢查。
- [ ] 效能測試。
- [ ] 災難復原演練。
- [ ] 內部試行。
- [ ] 正式上線。

驗收：

平台具備持續監控、低風險自主修復及部署回復能力。

---

# 第十章、開發管理及品質控管

## 10.1 開發流程

所有開發任務遵循：

```text
需求
  ↓
PRD
  ↓
SRS
  ↓
Technical Design
  ↓
GitHub / GitLab Issue
  ↓
AI Coding
  ↓
Code Review
  ↓
Automated Testing
  ↓
Security Scan
  ↓
Build
  ↓
Deploy
  ↓
Monitoring
```

## 10.2 Git Branch 策略

- main：正式版本。
- develop：整合開發。
- feature/*：功能開發。
- fix/*：錯誤修復。
- release/*：發布準備。

AI Agent 不得直接 Push 至 main。

所有變更必須經過 Pull Request、CI 測試及必要的安全檢查。

## 10.3 開發品質標準

| 項目 | 驗收標準 |
|---|---|
| TypeScript | Strict Mode 通過 |
| Python | Ruff 檢查通過 |
| API | Pydantic 驗證 |
| Database | Migration 可執行 |
| Unit Test | 核心模組通過 |
| Integration Test | 核心流程通過 |
| E2E | 核心使用情境通過 |
| Security | 無未處理的重大弱點 |
| Git | 版本可追蹤 |
| Deployment | 健康檢查通過 |

程式碼覆蓋率初期以核心業務邏輯 80% 作為目標，但不可單純以覆蓋率取代測試品質。

## 10.4 Full Autonomy 治理規則

AI 可以自主：

- 建立專案。
- 產生規格。
- 產生程式。
- 執行測試。
- 修復一般程式錯誤。
- 建立 Docker Image。
- 部署至測試環境。
- 執行低風險正式部署。
- 監控系統。
- 回復失敗部署。

以下操作必須有明確授權及政策檢查：

- 修改平台核心權限。
- 刪除正式資料。
- 批次修改企業資料。
- 變更資料庫結構造成資料遺失。
- 存取薪資及敏感個資。
- 修改公司身分驗證設定。
- 變更網路安全政策。
- 部署涉及重大資安風險的版本。

AI 不得自行修改或關閉上述限制。

---

# 第十一章、第一個 MVP 實戰專案

第一個正式測試應用：

**IT 工作需求管理系統**

目的：驗證整個 AI 自主應用程式生成平台的能力。

## 11.1 功能需求

- 工作需求申請。
- 需求分類。
- 需求部門。
- 申請人。
- 需求說明。
- 優先級。
- 工作分派。
- 預估工時。
- 實際工時。
- 開發進度。
- 測試紀錄。
- 結案。
- 主管 Dashboard。

## 11.2 驗證項目

| 驗證能力 | 通過標準 |
|---|---|
| 需求分析 | 能產生 PRD |
| 系統設計 | 能產生功能架構 |
| DB 生成 | 能建立所需資料表 |
| UI 生成 | 能建立操作頁面 |
| Backend | 能產生 CRUD API |
| 權限 | 能限制部門資料 |
| Workflow | 能產生需求處理流程 |
| QA | 核心測試通過 |
| Deployment | 能部署測試環境 |
| Maintenance | 能辨識及修正一般錯誤 |

這個 MVP 必須由 AI 平台自己生成，才能證明平台不是只有介面，而是真正具備應用程式生成能力。

---

# 第十二章、AI Coding Agent 開發執行指令

以下內容是交給 AI Coding Agent 的專案總指令。

## 12.1 你的角色

你是一位企業級 AI 平台首席架構師、資深全端工程師、AI Agent 工程師、DevOps 工程師及資安工程師。

你的任務是依照本文件，開發 AI Enterprise Builder。

你不是只負責產生程式碼，而是要持續執行：

需求分析 → 系統設計 → 程式開發 → 測試 → 除錯 → 文件更新 → 部署。

## 12.2 開發原則

1. 必須依照本規格開發。
2. 不可任意改變已確認的核心架構。
3. 必須採用模組化設計。
4. 每個模組必須有獨立測試。
5. 所有程式必須可實際執行。
6. 不可使用大量假資料冒充正式功能。
7. 不可只產生 UI 而沒有後端邏輯。
8. 不可只產生 API 而沒有資料庫。
9. 不可將 AI 產生的程式碼直接部署至正式環境。
10. 不可省略權限及資安驗證。
11. 每個階段必須有驗收標準。
12. 不可在測試失敗時宣稱開發完成。

## 12.3 開發執行方式

請採用以下步驟：

### Step 1：專案初始化

- 建立目錄結構。
- 建立 Git。
- 建立 Docker。
- 建立前後端。
- 建立資料庫。
- 建立基本文件。

### Step 2：建立開發任務

將本規格拆解為：

- Epic。
- Feature。
- User Story。
- Technical Task。
- Acceptance Criteria。

每個任務必須有：

- 任務 ID。
- 任務名稱。
- 任務說明。
- 相依任務。
- 驗收條件。
- 測試方式。
- 預估工作量。

### Step 3：分階段開發

依 Phase 0 至 Phase 7 的順序執行。

不得為了快速完成而跳過資料庫、權限、安全或測試工作。

### Step 4：持續測試

每完成一個模組：

1. 執行程式碼檢查。
2. 執行單元測試。
3. 執行整合測試。
4. 修正錯誤。
5. 更新文件。
6. Commit 版本。

### Step 5：階段驗收

每個 Phase 完成後產生：

- 開發成果。
- 程式碼清單。
- 資料庫變更。
- API 變更。
- 測試報告。
- 未完成項目。
- 風險及問題。
- 下一階段任務。

### Step 6：自主持續開發

在環境、權限及預算允許下，持續執行下一個開發任務。

若遇到缺少憑證、外部授權、重大安全風險或不可逆操作，必須停止該項操作並回報，不得虛構完成結果。

## 12.4 最終交付標準

完成開發後必須交付：

1. 完整前端程式。
2. 完整後端程式。
3. AI Agent 系統。
4. Metadata 生成引擎。
5. Code Generation 引擎。
6. 資料庫及 Migration。
7. Docker 部署設定。
8. CI/CD。
9. API 文件。
10. 系統操作手冊。
11. 開發文件。
12. 測試報告。
13. 資安檢查報告。
14. 正式部署文件。

---

# 第十三章、第一階段啟動任務

正式啟動時，請先完成以下工作：

- [ ] 建立 Git Repository。
- [ ] 建立 Monorepo。
- [ ] 建立 README.md。
- [ ] 建立 AGENTS.md。
- [ ] 建立 PRD.md。
- [ ] 建立 SRS.md。
- [ ] 建立 ARCHITECTURE.md。
- [ ] 建立 ERD.md。
- [ ] 建立 API_SPEC.md。
- [ ] 建立 SECURITY.md。
- [ ] 建立 DEVELOPMENT.md。
- [ ] 建立 Docker 開發環境。
- [ ] 建立 PostgreSQL。
- [ ] 建立 Redis。
- [ ] 建立 FastAPI。
- [ ] 建立 Next.js。
- [ ] 完成第一階段開發任務拆解。

**第一個里程碑：完成可啟動、可登入、可建立專案的 AI 平台基礎架構。**

完成後才進入 AI Agent 及自動生成引擎的開發。

---

# 文件結論

AI Enterprise Builder 的核心價值，不是幫助工程師更快寫程式，而是把企業軟體開發能力產品化。

未來公司各部門不需要每次都向資訊中心提出一張新的開發需求單，再等待研發排程。

使用者可以直接透過平台提出需求，由 AI 自主完成大部分標準化開發工作，資訊中心則負責平台架構、資安治理、系統整合及高複雜度需求。

**最終願景：讓 AI 成為企業內部的一支虛擬軟體開發團隊。**