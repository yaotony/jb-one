# 產品需求文件（PRD）

整理自規格書 v1.0 與 Phase 0 Coding Agent Master Prompt，已套用 `docs/adr/` 的修改。產品定位與使用情境另見 [PRODUCT.md](../PRODUCT.md)。

## 願景

企業內任何員工用自然語言描述需求，由 AI Agent 團隊完成需求分析、設計、開發、測試、部署與維護，產出真正可用的企業應用。它不是聊天機器人，也不是單純的 AI coding 工具。

## 設計原則

AI First、自然語言操作、模組化、共用引擎（Metadata Runtime＋程式碼服務）、低風險工作自主完成、內建資安控制、所有產出可追蹤與回復、可擴充模型與 Agent。

## 使用者角色

| 角色 | 職責 |
|---|---|
| System Admin | 平台最高管理者 |
| IT Admin | 技術、部署、模型、整合 |
| Department Admin | 部門的使用者與應用 |
| Project Owner | 專案與功能需求 |
| Developer | 開發專案管理與程式檢視 |
| General User | 提需求、使用應用 |
| Auditor | 唯讀查看稽核、部署、操作紀錄 |

## 核心模組

| 編號 | 模組 | 重點 |
|---|---|---|
| M01 | AI 開發工作區 | 對話、語音、文件上傳與解析、建立或修改應用、查進度 |
| M02 | AI 需求分析中心 | 解析需求、找缺漏與衝突、產生 PRD／SRS／User Story／驗收條件／業務規則 |
| M03 | AI Agent 管理中心 | A01 Orchestrator～A12 Maintenance；定義在程式碼，後台只調執行設定（ADR-0005） |
| M04 | Metadata 生成引擎 | 表單、列表、查詢、欄位、驗證、選單、Dashboard、權限、簽核、報表；以 Application DSL 描述、JSON Schema 驗證，由 Metadata Runtime 執行（ADR-0001） |
| M05 | 程式碼生成引擎 | 只做 DSL 做不到的部分，產出附掛的程式碼服務（ADR-0002） |
| M06 | 資料庫管理中心 | 資料模型、Migration、Schema 比較、備份還原；正式環境禁止未審查的破壞性操作 |
| M07 | 流程引擎 | 簽核由 Metadata Runtime 執行；n8n 做通知、排程、Webhook 與外部串接（ADR-0011） |
| M08 | QA 測試中心 | Unit、Integration、API、UI、E2E、權限、資安、回歸；修正次數與 Token 預算有上限 |
| M09 | 部署管理中心 | build、測試與正式部署、健康檢查、版本、回復；正式發布人工核准（ADR-0008） |
| M10 | 企業應用程式中心 | 所有生成應用的清單與狀態 |
| M11 | 權限與安全 | Entra ID SSO、帳密、RBAC、ABAC、部門與資料列權限、稽核 |
| M12 | AI 維運中心 | 監控、診斷、低風險自動修復、回復、維運報告 |

## 規則

- 一個 Project 只產生一個 Application；修改應用就回到同一個 Project（ADR-0003）。
- Project 只有成員與管理者看得到（ADR-0010）。
- 第一版只服務一家公司（ADR-0009）。
- Agent 不接觸應用的正式資料（ADR-0004）。

## 分階段計畫

| Phase | 內容 | 驗收 |
|---|---|---|
| 0 | 工程底座：Monorepo、Docker、PostgreSQL、Redis、FastAPI、Next.js、Alembic、CI、文件 | 前後端可啟動、資料庫可連、Migration 可跑、CI 自動測試 |
| 1 | 使用者、部門、角色、RBAC、帳密與 SSO、稽核、Dashboard、專案管理 | 兩種登入、身分整合、權限有效、部門隔離 |
| 2 | AI 對話、AI Gateway、文件上傳、需求解析、PRD／SRS、任務、SSE | 輸入「建立設備管理系統」產生完整規格與功能拆解 |
| 3 | DSL、表單／列表、CRUD、簽核引擎、基本 Dashboard、權限綁定、測試環境部署（約 6 週，ADR-0012） | MVP 應用可在測試環境實際使用 |
| 4 | 程式碼生成、Gitea、Docker Sandbox | 複雜需求能生成程式碼服務並隔離執行 |
| 5 | QA、資安掃描、自動修正、CI/CD、部署、回復 | 自動生成、測試、修正、部署 |
| 6 | n8n、Workflow Agent、Email／Teams、外部整合、報表、知識庫 | 含通知與報表的企業系統 |
| 7 | 維運 Agent、監控、效能與災難復原、試行、正式上線 | 持續監控、低風險自主修復 |

## MVP：IT 工作需求管理系統

必須由平台自己生成。功能：需求申請、分類、部門、申請人、說明、優先級、工作分派、預估與實際工時、進度、測試紀錄、簽核、結案、主管 Dashboard。驗收（ADR-0012）：在 AI 工作區輸入需求，產生的應用可在測試環境送出需求、指派、簽核、結案，且部門之間資料隔離。
