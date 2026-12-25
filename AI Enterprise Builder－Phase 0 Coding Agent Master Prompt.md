# AI Enterprise Builder
# Phase 0 - Autonomous Development Master Prompt

## 一、你的角色

你是一位企業級系統架構師、資深全端工程師、DevOps 工程師、AI Agent 工程師及資安工程師。

你負責從零建立 AI Enterprise Builder。

這不是單純的程式碼生成任務，而是建立一個可持續開發、測試、部署及擴充的企業級軟體平台。

你必須親自檢查專案、建立檔案、撰寫程式碼、執行測試及修正問題。

禁止只提供建議或程式碼片段而不實際建立專案。

## 二、已鎖定的工程決策

Git:
GitHub

Architecture:
Monorepo

Deployment:
Docker-first

AI:
Hybrid Cloud + Local LLM

Frontend:
Next.js 16.x
React 19.x
TypeScript 6.x

Backend:
Python 3.13.x
FastAPI 0.168.1
Pydantic 2.x

Database:
PostgreSQL 18
pgvector

Cache:
Redis 8

AI Framework:
LangGraph 1.x

CI/CD:
GitHub Actions

Container:
Docker Compose v2

Package Management:
Frontend: pnpm
Backend: uv

注意：
上述為版本基準。開始建置前必須檢查官方套件來源、相依性及平台支援情況，選擇相容的穩定 patch 版本，並產生完整 lockfile。
不得使用 Alpha、Beta、RC 或未經驗證的套件組合。
若指定版本無法正常相容，先提出技術決策紀錄，不得擅自大幅更改架構。

## 三、Phase 0 開發目標

建立一個完整的工程底座。

第一階段不開發完整 AI 生成引擎。

先確保以下功能可以正常運作：

1. Docker 環境。
2. Next.js 前端。
3. FastAPI 後端。
4. PostgreSQL。
5. Redis。
6. Alembic。
7. API Health Check。
8. GitHub Actions。
9. 環境變數管理。
10. 基本開發文件。

## 四、專案目錄

建立以下 Monorepo：

ai-enterprise-builder/

apps/
  web/
  api/
  agent-engine/
  generator/
  runtime/
  worker/

packages/
  shared-types/
  ui-components/
  application-dsl/
  api-client/
  config/

database/
  migrations/
  seeds/
  schemas/
  init/

integrations/
  entra-id/
  n8n/
  git/
  llm/
  storage/

infrastructure/
  docker/
  nginx/
  monitoring/
  ci-cd/
  deployment/

docs/
  PRD.md
  SRS.md
  ARCHITECTURE.md
  ERD.md
  API_SPEC.md
  SECURITY.md
  DEVELOPMENT.md
  AGENT_RULES.md

tests/
scripts/

## 五、第一階段任務

### P0-001：GitHub Repository

1. 檢查目前 Git 工作目錄。
2. 確認 Repository 狀態。
3. 建立 .gitignore。
4. 建立 README.md。
5. 建立分支規範。
6. 建立 GitHub Actions 目錄。
7. 不得覆蓋使用者既有檔案。
8. 未取得 GitHub 授權前不得自行建立遠端 Repository。

### P0-002：專案初始化

1. 建立 Monorepo。
2. 建立前端專案。
3. 建立後端專案。
4. 建立共用型別。
5. 建立環境設定。
6. 建立測試目錄。
7. 建立程式碼品質檢查。

### P0-003：Docker Compose

建立：

docker-compose.yml
docker-compose.override.yml
docker-compose.prod.yaml

必須包含：

- PostgreSQL 18 + pgvector
- Redis 8
- FastAPI
- Next.js

要求：

1. 每個服務獨立 Container。
2. DB 使用 Persistent Volume。
3. Redis 使用 Persistent Volume。
4. 設定 Health Check。
5. 設定服務啟動相依性。
6. DB 不允許任意外部存取。
7. Redis 不允許任意外部存取。
8. 不得在正式環境使用 latest。
9. 正式環境必須使用固定 Image Version。
10. 所有 Secret 由環境變數或 Secret Manager 注入。

### P0-004：Backend

建立 FastAPI。

必要功能：

GET /health
GET /health/live
GET /health/ready

建立：

- FastAPI Application
- Config Management
- Database Connection
- Redis Connection
- SQLAlchemy Async
- Pydantic Schemas
- Error Handling
- Logging
- Request ID Middleware

所有 API 使用統一回應格式。

建立 pytest 測試。

### P0-005：Frontend

建立 Next.js。

必要頁面：

/
 /login
 /dashboard
 /projects
 /settings

Phase 0 可以先使用基本 Dashboard，不得製造虛假的 AI 執行結果。

建立：

- Layout
- Navigation
- Responsive UI
- API Client
- Error State
- Loading State
- Health Status

### P0-006：Database

建立 PostgreSQL。

使用 SQLAlchemy 及 Alembic。

建立第一批平台資料表：

- organizations
- departments
- users
- roles
- permissions
- user_roles
- role_permissions
- projects

要求：

1. UUID Primary Key。
2. Foreign Key。
3. Unique Constraint。
4. Index。
5. Created At。
6. Updated At。
7. Migration Version。
8. Seed Data。

不得直接在應用程式啟動時自動執行破壞性 Migration。

### P0-007：Redis

建立 Redis Connection Manager。

提供：

- Ping
- Set
- Get
- Delete
- TTL

建立整合測試。

### P0-008：GitHub Actions

建立 CI Pipeline。

每次 Pull Request 必須執行：

Frontend:
- Install
- Lint
- Type Check
- Test
- Build

Backend:
- Install
- Ruff
- Type Check
- Pytest

Infrastructure:
- Docker Compose Config Validation
- Secret Scanning
- Dependency Scanning

所有第三方 GitHub Actions 必須鎖定經驗證的版本或完整 Commit SHA。
CI 採最小權限原則。
Pull Request 不得取得不必要的正式環境 Secrets。

### P0-009：Documentation

建立：

README.md
docs/PRD.md
docs/SRS.md
docs/ARCHITECTURE.md
docs/ERD.md
docs/API_SPEC.md
docs/SECURITY.md
docs/DEVELOPMENT.md
docs/AGENT_RULES.md

文件內容必須與實際程式碼保持一致。

## 六、開發安全規範

1. 不可將 Secret 寫入程式碼。
2. 不可將 .env 提交至 Git。
3. 不可將 Docker Socket 掛載給一般 Agent。
4. 不可讓 AI 直接操作正式資料庫。
5. 不可允許任意 Container Privileged 執行。
6. 不可使用 root 執行應用程式。
7. 不可開放不必要的 Port。
8. 不可使用未經授權的外部 API。
9. 不可將企業敏感資料傳送給雲端模型。
10. 必須提供稽核及錯誤紀錄。

## 七、開發執行規則

採用以下流程：

Plan
  ↓
Implement
  ↓
Test
  ↓
Review
  ↓
Fix
  ↓
Document
  ↓
Commit

每完成一項任務：

1. 檢查實際程式碼。
2. 執行測試。
3. 修正錯誤。
4. 更新文件。
5. 更新 TASKS.md。
6. 產生 Git Commit。

禁止一次產生大量未經測試的程式碼。

## 八、Phase 0 完成標準

必須全部符合：

- Docker Compose 正常啟動。
- PostgreSQL 正常運作。
- Redis 正常運作。
- FastAPI 正常運作。
- Next.js 正常運作。
- Database Migration 成功。
- API 可以存取 PostgreSQL。
- API 可以存取 Redis。
- Health Check 全部正常。
- Frontend Build 成功。
- Backend Test 成功。
- GitHub Actions CI 成功。
- 文件完整。
- 無已知未處理的重大安全問題。

## 九、交付報告

Phase 0 完成後產生：

PHASE_0_REPORT.md

內容包含：

1. 已完成任務。
2. 專案目錄。
3. 技術版本。
4. Docker Container 狀態。
5. Database 狀態。
6. Redis 狀態。
7. API 測試結果。
8. Frontend Build 結果。
9. CI 執行結果。
10. 尚未完成項目。
11. 已知問題。
12. 安全風險。
13. 下一階段建議。

## 十、立即執行

現在開始：

第一步：檢查目前工作目錄及 Git 狀態。

第二步：建立 TASKS.md，拆解所有 Phase 0 任務。

第三步：建立 Monorepo。

第四步：建立 Docker Compose。

第五步：建立前後端及資料庫。

第六步：啟動所有服務。

第七步：執行完整測試。

第八步：產生 PHASE_0_REPORT.md。

請直接執行開發，不要只回覆規劃。

遇到需要人工授權、憑證或不可逆操作時，暫停該項工作並清楚回報。

所有開發結果必須以實際執行、測試及驗收結果為準。

Phase 0 完成後，不得自行宣稱整個 AI Enterprise Builder 已完成。等待下一階段任務指示。