# MVP 驗收劇本：IT 工作需求管理系統

依 [ADR-0012](adr/0012-mvp-at-end-of-phase-3.md) 的 Phase 3 驗收：

> 在 AI 工作區輸入 IT 工作需求管理系統的需求，平台產生的應用可以在測試環境實際使用，包括送出需求、指派、簽核、結案，而且部門之間的資料互相隔離。

這份劇本給 owner **照著手動跑一次**（規格書第 11 章的第一個 MVP 專案）。每一步寫「操作」「預期畫面」「檢查點」；檢查點通過才進下一步。跑完把第 14 節的結果範本貼回 issue #85（P3-g）。

**這份劇本還沒有被跑過。** 程式與測試都完成，但真模型（Anthropic）、docker 全開的完整環境與瀏覽器畫面沒有人實際走過，見 [PHASE_3_REPORT.md](../PHASE_3_REPORT.md) 的「尚未驗證」。「預期畫面」是依前端元件與 API 契約寫的，實際文案若有出入，以「檢查點」描述的行為為準，並在結果裡註明。

## 0. 前置條件

| 項目 | 做法 |
|---|---|
| 平台全開 | `cp .env.example .env`，改掉密碼與 `RUNTIME_DB_PASSWORD`、`RUNTIME_ADMIN_DB_PASSWORD`，設 `SEED_ADMIN_EMAIL`、`SEED_ADMIN_PASSWORD`、`ANTHROPIC_API_KEY`；`make up`、`make migrate`、`make seed`（細節見 [DEVELOPMENT.md](DEVELOPMENT.md)） |
| 服務健康 | `curl -s http://127.0.0.1:8000/health/ready` 與 `curl -s http://127.0.0.1:8001/runtime/health/ready` 都回 200；`make ps` 看到 api、runtime、worker、web 都是 healthy |
| 模型 | 「AI Agent 中心 › 模型管理」按「測試連線」成功（會花一次很小的費用）。整段生成約花數十萬到上百萬 Token，月預算 `AI_MONTHLY_BUDGET_TWD`（預設 3000）要夠 |
| Gitea、Sandbox | **不需要**：IT 工作需求管理系統完全是 Metadata 應用，不需要程式碼服務（沒有 Gitea 設定時 Project 照樣建立，只是應用 repo 記為失敗，不影響這份劇本） |
| 瀏覽器 | 準備兩個以上的瀏覽器設定檔或無痕視窗，方便同時登入不同使用者 |

只想驗證 runtime（不花模型費用）時，可以略過第 3～5 步，改用 `make import-example-dsl PROJECT_ID=<project uuid>` 匯入範例 DSL 後手動部署（[DEVELOPMENT.md](DEVELOPMENT.md)「從範例 DSL 到開啟測試環境」），再從第 6 步開始；結果要註明「用範例 DSL，沒有驗證 AI 生成」。

### 測試帳號與組織

由 System Admin 在「設定」建立（`/settings/departments`、`/settings/users`）。三個部門、七位使用者；密碼至少 12 字元，勾「允許帳號密碼登入」；平台角色一律 General User 即可（應用裡的權限來自應用角色），Project Owner 另給 Project Owner 角色。

| 員工編號 | 部門 | 平台角色 | 在劇本中的身分 | 應用角色（第 7 步指派） |
|---|---|---|---|---|
| `admin`（seed） | 預設部門 | System Admin | 管理者：建立帳號、指派應用角色 | — |
| `owner01` | 資訊部 | Project Owner | 建立 Project、確認文件、開始生成 | — |
| `it01` | 資訊部 | General User | 資訊部人員：評估、指派、處理、結案 | `it_staff` |
| `sales_mgr` | 業務部 | General User | 業務部主管（設為部門主管） | `manager` |
| `sales01` | 業務部 | General User | 業務部申請人 | 預設角色 `applicant`（不用指派） |
| `fin_mgr` | 財務部 | General User | 財務部主管（設為部門主管） | `manager` |
| `fin01` | 財務部 | General User | 財務部申請人 | 預設角色 `applicant`（不用指派） |

建立部門「資訊部」「業務部」「財務部」後，到各部門編輯畫面的「搜尋主管」把 `sales_mgr`、`fin_mgr` 設為主管（`departments.manager_user_id`，ADR-0017）；簽核的「申請人部門主管」從這裡解析，**沒有設主管而且上層部門也沒有時，送出簽核會失敗**（422 `APPROVER_UNRESOLVED`）。

**檢查點 0**：`GET /api/v1/auth/me`（用各帳號登入後）的 `department.name` 正確；`/settings/departments` 的「主管」欄顯示業務部＝`sales_mgr`、財務部＝`fin_mgr`。

## 1. 登入

**操作**：用 `owner01` 開 <http://127.0.0.1:3000/login>，輸入員工編號與密碼。

**預期畫面**：導到 `/dashboard`（側欄「儀表板」）。儀表板有「專案」數字；沒有待簽時「等我簽核」顯示 0（這兩個欄位只有在 runtime 連得到時才出現）。

**檢查點**：側欄看得到「儀表板」「專案」「應用程式中心」；沒有 System Admin 才有的「設定」。登入失敗只會看到同一則「帳號或密碼錯誤」類訊息，不會區分原因。

## 2. 建立 Project

**操作**：「專案」→ 新增，名稱填「IT 工作需求管理」，部門選資訊部。

**預期畫面**：專案頁；可以按「開啟 AI 開發工作區」。

**檢查點**：`GET /api/v1/projects/{id}/application` 回一個 `status=draft` 的 Application，`code` 形如 `it_<slug>_<id 前 6 碼>`（記下來，下稱 `<code>`，下面的 SQL 與網址都用它）。一個 Project 只有一個 Application（ADR-0003）。

## 3. 輸入需求、確認文件

**操作**：在 AI 工作區輸入下面這段需求（與 `scripts/ai-smoke.py --mvp` 的預設文字相同，內容來自規格書 11.1）：

> 請幫我建一套「IT 工作需求管理系統」。員工可以提出工作需求，填寫需求標題、需求分類、優先級、需求說明、期望完成日與預估工時。需求要由申請人所屬部門的主管核准；預估工時超過 40 小時的，核准後還要由資訊部評估。核准後由資訊部指派處理人員，處理人員更新開發進度與測試紀錄，結案時填寫實際工時。申請人只能看到自己的需求，部門主管只能看到自己部門的需求，資訊部可以看到全部。主管要有一個 Dashboard，看各狀態件數、各部門件數與本月結案數。

**預期畫面**：

1. 對話出現你的訊息；右欄進度面板的工單依序出現階段（需求分析 →〔確認文件閘門〕→ 應用架構 → 資料模型 → UI 生成 → 流程 → 產生版本與測試部署 → 架構設計 → …），Token 與成本即時增加。
2. Requirement Agent 可能先回問釐清問題（編號列出）：直接在對話回答（「請依常見做法決定，不確定的列進待釐清問題」即可）。
3. 需求分析完成後出現 PRD、SRS、使用者故事、驗收條件、業務規則與 `REQUIREMENTS.json` 共六份文件；右欄出現「需求文件待確認」區塊：標題「需求文件 v1：已確認 0/6」、六份文件各有「待確認」膠囊、「確認這一版文件」按鈕；**任務停住，沒有繼續生成**。

**操作**：點開文件預覽，內容應涵蓋：需求單欄位、兩關簽核（含 40 小時條件）、三種資料範圍、Dashboard。不滿意就在對話說明修改，AI 會重跑需求分析、產新版文件並停回這個區塊。滿意就按「確認這一版文件」（一次確認六份），膠囊都變「已確認」、計數 6/6。

**檢查點**：

- 六份文件的狀態都是「已確認」（`GET /api/v1/projects/{id}/specifications`，`status=confirmed`）。
- 任務父狀態是 `waiting_user`、`result.waiting_reason=confirm_documents`（任務管理頁 `/agents/tasks` 看得到）。
- 只有 Project Owner 或任務發起人看得到可按的「開始生成應用」；其他成員只看到提示「只有專案 Owner 或任務發起人可以開始生成」。

## 4. 開始生成

**操作**：按「開始生成應用」。

**預期畫面**：進度面板繼續跑 `app_skeleton`（應用架構）→ `data_model`（資料模型）→ `ui`（UI 生成）→ `workflow`（流程）；**每個階段完成就在右欄出現一張產出卡**：

| 產出卡 | 應有的內容 |
|---|---|
| 模組與選單 | 一個實體、三個左右的角色、列表／表單／明細／Dashboard 頁與選單 |
| 資料模型 | 需求單實體與欄位（標題、分類、優先級、說明、期望完成日、預估工時、處理人員、進度、實際工時、測試紀錄、結案時間），以及申請人看本人、主管看本部門、資訊部看全部的資料範圍 |
| 頁面 | 需求單列表、提出需求表單、需求單明細、需求總覽儀表板 |
| 簽核流程 | 送出 → 主管核准（預估工時 > 40 再由資訊部評估）→ 指派 → 處理 → 結案，退回補件 |

每張卡可以展開看欄位與流程；AI 偶爾讓某一段 DSL 驗證不過，會自動回饋模型重交（次數用盡才失敗，任務 `failed`、原因 `dsl_invalid`）。

**檢查點**：任務管理頁看得到每個階段的 Token、成本與耗時；四個 DSL 階段都是 `succeeded`。

## 5. 組裝與自動部署

**預期畫面**：進度面板的「產生版本與測試部署」（`app_release`；細項：組裝並驗證應用定義、建立應用版本、檢查資料結構變更、部署到測試環境）執行，結束後對話出現 Agent 訊息「應用「IT 工作需求管理系統」v1 已部署到測試環境。」（列出這一版的內容），結尾是連結 `/apps/<code>/test`（版本卡另有「開啟測試環境」）；接著「架構設計」（A03 的服務合約）判斷沒有任何程式碼服務，資料庫設計、後端、前端、建置與檢查、測試環境部署這幾格**被略過**（`skipped`，後端與前端顯示「Metadata 應用不需要（沒有程式碼服務）」）——這個系統不需要程式碼服務，任務整體 `succeeded`。若 AI 認為需要程式碼服務，任務會停在「待確認服務合約」：那已超出 MVP 的範圍，記在結果裡，按「確認合約」之前先回報 owner。

**檢查點**：

- 應用程式中心 → 這個應用 → 「版本」：有一個版本（v1），狀態「已部署」，標示「目前測試版本」；「部署紀錄」一筆 `succeeded`。
- 應用概覽狀態是 `testing`。
- 資料庫有應用 schema 與固定表：

  ```bash
  docker compose exec postgres psql -U jb_one -d jb_one -c '\dt app_<code>_test.*'
  # 預期：work_request（實體表）與 schema_meta、approval_instances、approval_steps、record_history、outbox
  ```

- 「版本」分頁展開 DSL 原文，和 `packages/application-dsl/jb_one_dsl/examples/it_request.json`（範例，也是 owner 驗收時比對 AI 產出的參考）逐項比對：實體欄位、三種權限範圍、簽核步驟與 40 小時條件、三個 Dashboard widget。**AI 的產出不需要逐字相同**，但功能要涵蓋；缺漏記進結果。

## 6. 指派應用角色

**操作**：用 `admin`（或 `owner01`，Project Owner 對自己的專案有管理權）開應用明細 → 「應用角色指派」。

**預期畫面**：列出來源版本 DSL 的角色（至少申請人 `applicant`＝預設角色、資訊部人員、主管），「還沒有任何指派」。

**操作**：「加入應用角色指派」：`it_staff` → 員工編號 `it01`；`manager` → `sales_mgr`；`manager` → `fin_mgr`；按「儲存指派」。（角色代碼以 AI 產出的 DSL 為準；名稱不同就選對應的角色。）

**預期畫面**：「已儲存」，列表出現三筆指派。

**檢查點**：`GET /api/v1/applications/{id}/role-assignments` 的 `assignments` 三筆 `role_known=true`；稽核 `application.role_assignments_changed` 有一筆。

## 7. 開啟測試環境與角色視角

**操作**：分別用 `sales01`、`sales_mgr`、`it01` 開 `http://127.0.0.1:3000/apps/<code>/test`（測試環境；`/apps/<code>` 是正式環境，應用發布前只顯示「這個應用尚未發布」）。

**預期畫面**（頂端都有警示色的「測試環境・資料可能被重設」條）：

| 使用者 | 左側選單 | 備註 |
|---|---|---|
| `sales01` | 需求管理 › 需求單、提出需求 | 沒有「需求總覽」 |
| `sales_mgr` | 需求管理 › 需求單；需求總覽 | 沒有「提出需求」（只有申請人能新增） |
| `it01` | 需求管理 › 需求單；需求總覽 | |

**檢查點**：`GET /runtime/test/apps/<code>/manifest`（Bearer 該使用者的 access token；舊路徑 `/runtime/apps/<code>/manifest?env=test` 仍可用，是測試環境的別名）三人的 `menu`、`entities[0].actions`、`scope` 與上表一致：`sales01` 是 `create/read/update` 與 `own`；`sales_mgr` 是 `read` 與 `department`；`it01` 是 `read` 與 `all`。

## 8. 兩個部門各送一張需求

**操作**：

1. `sales01`：「提出需求」→ 填「業務報表新增欄位」、分類「報表」、優先級「普通」、說明、預估工時 `16` → 儲存。
2. 導到需求單明細，狀態「草稿」；標題列有「送出簽核」按鈕 → 按下、確認。
3. `fin01`：同樣「提出需求」→ 「財務系統串接新銀行」、分類「系統開發」、優先級「高」、預估工時 **`60`** → 儲存 → 送出簽核。

**預期畫面**：

- 儲存後導到明細，欄位內容正確、狀態「草稿」；「異動紀錄」有一筆「建立」。
- 送出後狀態變「待主管核准」；明細的「簽核鏈」顯示第一關「主管核准」、核准人是申請人所屬部門的主管（`sales01` 的是 `sales_mgr`，`fin01` 的是 `fin_mgr`），狀態「待簽」。預估工時 60 的單，簽核鏈第二關「資訊部評估」顯示「等待中」；16 小時的單，第二關在送出當下就顯示「條件不成立，已跳過」（步驟條件在送出時求值）。
- 送出後申請人不能再編輯或刪除（按鈕消失；用 API 改會回 409 `RECORD_NOT_EDITABLE`）。

**檢查點**：

```bash
docker compose exec postgres psql -U jb_one -d jb_one -c \
  'select title, state, created_department_id from app_<code>_test.work_request order by created_at;'
docker compose exec postgres psql -U jb_one -d jb_one -c \
  'select entity, status, current_step from app_<code>_test.approval_instances;'
docker compose exec postgres psql -U jb_one -d jb_one -c \
  'select event_type, payload->>$$to_state$$ from app_<code>_test.outbox order by id;'
```

預期兩張單分別是 `pending_manager`、各有一筆 `in_progress` 的簽核單，`outbox` 有兩筆 `record.submitted`（`published_at` 是空的：發送程序在 Phase 6 才有）。

## 9. 部門隔離（送出之後立刻確認）

**操作與預期畫面**：

| 使用者 | 開「需求單」列表 | 預期 |
|---|---|---|
| `sales01` | 列表 | 只有「業務報表新增欄位」一筆 |
| `fin01` | 列表 | 只有「財務系統串接新銀行」一筆 |
| `sales_mgr` | 列表 | 只有業務部的那筆（看不到財務部的單） |
| `fin_mgr` | 列表 | 只有財務部的那筆 |
| `it01` | 列表 | 兩筆都看得到 |

**操作**：用 `sales01` 的 access token 直接讀財務單的明細（在財務單明細網址取得 record id；access token 可由 `POST /api/v1/auth/login` 取得）：

```bash
curl -s -H "Authorization: Bearer $SALES01_TOKEN" \
  "http://127.0.0.1:8001/runtime/test/apps/<code>/entities/work_request/records/<財務單 id>"
```

**檢查點**：回 **404**「找不到這筆資料」，且與「id 不存在」「已刪除」的回應完全一樣（不洩漏資料存在）；列表 API `…/records?env=test` 的 `meta.total` 是 1。`sales_mgr` 讀財務單明細同樣 404——**但**「待簽」例外：核准人（`fin_mgr`）即使沒有 read 範圍也能開自己要簽的那張單。

## 10. 主管簽核

**操作與預期畫面**：

1. `fin_mgr` 開儀表板：「等我簽核」是 1；點進「我的待簽」（`/applications/inbox`）：列出這個應用的一筆，欄位有應用、資料（需求標題）、申請人（`fin01`）、送出時間、關卡「主管核准」。**`sales_mgr` 的待簽只有業務部那一張，`fin_mgr` 看不到業務部的單，反之亦然。**
2. `fin_mgr` 在待簽點進財務單明細 → 標題列有「核准」「退回」。先測退回：按「退回」，不填意見直接確定 → 驗證訊息「退回時必須填寫意見」；填「預估工時請再確認」→ 確定。單的狀態變「退回補件」，簽核鏈顯示「已退回」與意見，異動紀錄多一筆退回。
3. `fin01`：開單 → 狀態「退回補件」可以編輯：把預估工時改 `60`（不變也可以）、補說明 → 儲存 → 再「送出簽核」。會建立**新的**簽核單（舊的保留在簽核鏈，新到舊排列）。
4. `fin_mgr`：核准（可填意見）。財務單進入「待資訊部評估」；簽核鏈第一關「已核准」，第二關「待簽」。
5. `it01` 開儀表板與「我的待簽」：財務單等 `it01` 評估；核准後狀態變「待指派」。
6. `sales_mgr`：核准業務單（16 小時，沒有第二關）→ 狀態直接變「待指派」。

**檢查點**：

- 退回、再送出、核准每一步在明細的「異動紀錄」都有一筆，`actor`、`from_state`／`to_state`、意見正確；兩關的單有兩個核准人的紀錄。
- `fin_mgr` 不能核准業務單（用 API 打 `POST …/records/<業務單 id>/approval/approve` 回 404 或 403，不會成功）；同一張單同一關重複核准回 409 `INVALID_TRANSITION`。
- `outbox`：`record.submitted`、`approval.rejected`、`record.submitted`、`approval.approved`（每關）、`approval.completed` 依序出現；`GET /api/v1/me/inbox` 各使用者的 `pending_total` 與畫面一致，核准完就歸零。

## 11. 指派、處理與結案

**操作**（`it01`）：

1. 開業務單明細（狀態「待指派」）→ 按「指派」→ 在「處理人員」選 `it01`（必填）→ 確定。狀態「已指派」，明細「處理情形」區塊的處理人員是 `it01`。
2. 「開始處理」→ 狀態「處理中」。
3. 「更新進度」→ 進度填 `40`、測試紀錄填「單元測試通過」→ 確定（可重複，每次都留異動紀錄）。
4. 「結案」→ 先不填實際工時按確定 → 欄位驗證「這個欄位必填」；填 `18` → 確定。
5. 財務單同樣跑一遍（或只跑到「處理中」，留給 Dashboard 看不同狀態的件數）。

**預期畫面**：結案後狀態「已結案」；明細自動帶入結案時間、進度 100；沒有任何轉換按鈕（最終狀態）。申請人（`sales01`）看得到進度、測試紀錄與已結案狀態，但沒有編輯或刪除按鈕。

**檢查點**：

- 非資訊部人員（`sales01`）看不到「指派」「開始處理」「結案」按鈕；用 API 執行 transition 回 403「你沒有執行「指派」的權限」。
- `select state, progress, actual_hours, closed_at from app_<code>_test.work_request` 的結案單：`closed`、`100`、`18.000000`、結案時間有值。
- outbox 有 `record.transitioned`（沒有簽核步驟的指派、開始處理、更新進度）與 `record.closed`。

## 12. Dashboard

**操作**：`sales_mgr`、`fin_mgr`、`it01` 各開左側「需求總覽」。

**預期畫面**：三張圖卡：

| 圖卡 | `it01`（全部） | `sales_mgr` | `fin_mgr` |
|---|---|---|---|
| 各狀態件數（長條，列出全部狀態，沒有資料的是 0） | 兩張單各在的狀態 | 只算業務單 | 只算財務單 |
| 各部門件數 | 業務部、財務部各 1 | 只有業務部 1 | 只有財務部 1 |
| 本月結案數 | 結案的單數（只結業務單就是 1） | 1 | 0 |

底部有「統計時間」。**檢查點**：數字是各人「資料列範圍」內的統計，不是全公司數字；`sales01`（申請人）沒有「需求總覽」選單，直接 `GET …/dashboards/overview` 回 403。

## 13. 平台層的收尾檢查

- 稽核（`/settings/audit`，System Admin）：`application.role_assignments_changed`、部署與（若有）重設測試資料的紀錄。**應用內的簽核與資料異動不寫平台稽核**，寫在應用 schema 的 `record_history`（明細的「異動紀錄」）。
- 重設測試資料（選做）：應用明細 → 「重設測試資料」→ 輸入 `<code>` 確認 → 列表變空、Dashboard 都是 0、結構還在，可以再跑一輪。
- 「資料可能被重設」條幅在每一頁都有。

## 14. 結果回報範本

把下面貼到 issue #85，每一步填 PASS／FAIL／略過與一句備註（FAIL 要附畫面截圖或 API 回應，並寫是哪個檢查點沒過）：

```text
環境：<日期>、commit <hash>、模型 <預設模型>、本次生成成本 NT$<金額>、瀏覽器 <名稱版本>
1 登入：
2 建立 Project：
3 需求與文件確認（回問 N 次、文件版本 vN）：
4 開始生成（四張產出卡、有無自動重交）：
5 組裝與自動部署（版本 vN、程式碼階段 skipped？）：
6 應用角色指派：
7 角色視角（選單、actions、scope）：
8 兩部門各送一張（簽核鏈、outbox）：
9 部門隔離（列表、404、total）：
10 主管簽核（退回、補件重送、兩關）：
11 指派、處理、結案：
12 Dashboard（三種視角的數字）：
13 收尾檢查：
AI 產出與範例 DSL 的差異（缺漏的功能）：
其他發現：
```

## 與規格書第 11 章驗證表的對照

| 驗證能力 | 通過標準 | 這份劇本的步驟 |
|---|---|---|
| 需求分析 | 能產生 PRD | 3 |
| 系統設計 | 能產生功能架構 | 3、4（模組與選單、資料模型產出卡） |
| DB 生成 | 能建立所需資料表 | 5（應用 schema 與 `work_request`） |
| UI 生成 | 能建立操作頁面 | 4、7、8 |
| Backend | 能產生 CRUD API | 8、11（Metadata 應用的「Backend」是 runtime 的實體 API，不產生程式碼，ADR-0001） |
| 權限 | 能限制部門資料 | 7、9、12 |
| Workflow | 能產生需求處理流程 | 4、10、11 |
| QA | 核心測試通過 | **不在這份劇本**：Phase 5 已提供（P5-b1 #75：部署到測試環境後平台依 DSL 自動產生並執行 API、權限、流程測試，MVP 範例 DSL 共 20 個案例；到應用明細的「測試」分頁或 QA 中心 `/qa` 看結果，驗證步驟見 `PHASE_5_REPORT.md`） |
| Deployment | 能部署測試環境 | 5（測試環境；正式環境發布已在 Phase 5 完成，走發布申請與核准，見 `docs/RELEASE_PROCESS.md`） |
| Maintenance | 能辨識及修正一般錯誤 | **不在這份劇本**：Phase 7 的 Maintenance Agent 另行驗收 |

## 常見失敗與處理

| 症狀 | 可能原因 | 處理 |
|---|---|---|
| 任務一直排隊中 | worker 沒起來或沒有 `ANTHROPIC_API_KEY` | `make ps`、`docker compose logs worker`；模型管理頁「測試連線」 |
| 任務失敗，原因 `dsl_invalid` | 模型連續幾次交不出合格的 DSL | 在任務管理頁重新執行；仍失敗就把任務明細的錯誤路徑貼進結果 |
| 部署失敗、日誌列出破壞性變更 | 同一個應用重新生成後欄位被移除或改型別（ADR-0015） | 應用明細 →「重設測試資料」後再部署，或用新欄位代碼 |
| `/apps/<code>/test` 顯示「你沒有這個應用的使用權限」 | 沒有任何應用角色（預設角色只在 DSL 宣告 `default: true` 時有） | 第 6 步指派 |
| 送出簽核回 422 `APPROVER_UNRESOLVED` | 申請人的部門（含上層）沒有設主管，或主管已停用 | 在 `/settings/departments` 設定主管 |
| 待簽是 0 但單在簽核中 | 核准人不是你，或簽核單屬於別的關卡 | 明細的簽核鏈看這一關的核准人 |
| 儀表板的「等我簽核」不出現 | runtime 沒設定內部密鑰或連不上（那兩個欄位會整組不出現，其他數字照常） | 確認 `RUNTIME_INTERNAL_SECRET` 在 api、worker、runtime 相同 |
