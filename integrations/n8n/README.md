# integrations/n8n

平台內建的 n8n：只執行**自動化流程**（通知、排程、外部串接），不保存業務狀態（ADR-0011）。
平台的業務事件經 outbox 可靠地送進 n8n；IT Admin 經平台反向代理打開 n8n 編輯器。

| 檔案 | 用途 |
|---|---|
| `workflows/jb-one-event-receiver.json` | 平台事件接收流程（驗章範例）：Webhook → 驗 HMAC 與去重 → 不符回 401 |
| `workflows/jb-one-scheduled-report.json` | 示範的**排程寄送報表**（P6-e #66）：`schedule.tick` → 收件人解析（應用角色 manager）→ 每位主管以自己的權限匯出報表 → 送 Email（Excel 附件）→ 回報執行結果。沒有頂層 `id`，`n8n-import` 不匯入；在自動化中心手動建立（見下方「示範流程：排程寄送報表給主管」） |
| `workflows/jb-one-spec-confirmed-notify.json` | 示範的**平台管理流程**（#63）：平台事件觸發 → 收件人解析（Project Owner）→ 送 Email → 回報執行結果。沒有頂層 `id`，`n8n-import` 不匯入；由 seed 寫進 `automation_flows`（草稿） |
| `import.sh` | compose 一次性服務 `n8n-import` 執行：把 webhook secret 套進流程、匯入 `workflows/*.json`（略過沒有 `id` 的平台管理流程）並啟用接收流程 |
| `nodes/` | 平台節點套件 `n8n-nodes-jb-one`（#63，TypeScript）：六個節點，見下方「平台節點套件」 |
| `build-nodes.sh` | compose 一次性服務 `n8n-nodes-build` 執行：build `nodes/` 並裝進 n8n 的社群節點目錄 |
| `db-init.sh` | compose 一次性服務 `n8n-db-init` 執行（postgres image 的 psql）：建立 n8n 專用的受限 DB Role 與它擁有的 `n8n` schema |

## 事件管線

```
業務交易（文件確認、任務結束）
  └─ 同一個交易寫 event_outbox（pending）
        └─ event-dispatcher（python -m jb_one_worker.dispatcher）
              └─ POST http://n8n:5678/webhook/jb-one-events（簽章）
                    └─ n8n：驗章 → 依事件 ID 去重 → 後續節點
```

- 平台程式：`apps/api/app/services/events.py`（寫事件）、`apps/api/app/services/event_delivery.py`
  （投遞、簽章、退避、告警）、`apps/worker/jb_one_worker/dispatcher.py`（投遞程序）。
- **at-least-once**：同一個事件可能送不只一次（逾時後重送、投遞程序重啟），n8n 端**必須用事件 ID 去重**。
- **n8n 停機**：業務照常成功，事件留在 outbox 退避重試（不設次數上限）；n8n 恢復後第一個成功的事件會
  把其他退避中的事件改成立即可送，積壓的事件自動補投。
- 事件之間**不保證順序**；需要順序時看 `occurred_at`。

### 事件型別（第一批）

| `event_type` | 觸發點 | `actor_user_id` | `data` |
|---|---|---|---|
| `specification.confirmed` | 規格文件標成已確認 | 確認的人 | `specification`（id、document_type、filename、version、status、conversation_id、superseded_ids）、`project`（id、name） |
| `agent_task.completed` | AI 生成任務（父任務）成功：整次生成跑完（需求文件確認、continue 之後的 Metadata 階段與部署，#86）；停在確認文件閘門時不發 | 發起任務的人 | `task`（id、name、task_type、agent_code、status、conversation_id、retry_count、started_at、completed_at、stages）、`error`＝null、`project` |
| `agent_task.failed` | AI 生成任務失敗（含送出、continue 或服務合約確認後佇列無法使用、等待憑證的部署被新部署取代、Maintenance Agent 的 `rerun_task` 停掉卡住的任務；後者會隨即重新排入佇列，同一任務之後還會再發一次結果事件） | 發起任務的人 | 同上；`error`＝{code, stage, detail_code}（只有代碼，沒有訊息全文） |

| `schedule.tick` | 平台排程到期（#62）；**只送給該流程**，沒有廣播 | NULL | `flow_id`、`flow_name`、`scheduled_for`（應觸發的時間，ISO 8601）、`project`（id、name）；重跑時多 `rerun_of_run_id` |
| `qa.completed` | QA 執行結束（`passed`／`failed`／`error`；取消不發，#152） | 觸發者 | `application`（id、code、name）、`version`（id、version）、`qa_run`（id、status）、`by_type`（各案例類型的 total、passed、failed，不含案例內容）、`project`（id、name） |

發布事件（`release.*`、`deployment.rolled_back`）見 `docs/API_SPEC.md`〈發布申請〉。

### 應用事件（Metadata Runtime，P6-a2 #68）

Metadata Runtime 的資料異動與簽核在**同一個應用交易**裡寫進同一個 `event_outbox`（ADR-0021），走同一條投遞管線
（同樣的簽章、去重、廣播＋流程副本）。測試與正式環境都會送出（看 `data.environment` 決定要不要處理測試環境），
QA 環境不送出。

| `event_type` | 觸發點 | `actor_user_id` |
|---|---|---|
| `record.created`／`record.updated`／`record.deleted` | 新增、修改（有變更才發，`changed_fields` 只列欄位代碼）、刪除記錄 | 操作的人 |
| `record.transitioned`／`record.closed` | 沒有簽核步驟的 transition／記錄進入 `final` 狀態 | 執行的人 |
| `approval.submitted` | 送簽 | 送出的人 |
| `approval.approved`／`approval.rejected` | 某位核准人核准／退回（`step_completed`／`step_rejected`） | 核准人 |
| `approval.returned` | 單被退回，記錄回到 `reject_to` 等申請人補件 | 退回的人 |
| `approval.completed` | 全部步驟完成 | 最後核准的人 |
| `approval.overdue` | 目前這一關等待超過 `APPROVAL_OVERDUE_HOURS`（runtime 設定，預設 24；同一關只提醒一次） | NULL |

`data` 共同欄位：`application`（id、code、name）、`environment`（`test`／`production`）、`entity`（code、name）、
`record_id`、`title`（`title_field` 的值）、`detail_page`、`applicant_id`、`current_approver_ids`、
`transition`／`from_state`／`to_state`／`step`（`{code, name}`）、`instance_id`；完整說明見 `docs/API_SPEC.md`
〈簽核引擎、我的待簽、應用 Dashboard〉。**不含 `title` 以外的欄位值**、姓名與 email。

典型的簽核通知流程（用平台節點，收件人一律由平台解析）：

- `approval.submitted` → 收件人解析「目前簽核人」→ 送 Email（通知主管有單要簽）
- `approval.overdue` → 收件人解析「目前簽核人」→ 送 Email（逾期提醒）
- `approval.completed`／`approval.returned` → 收件人解析「申請人」→ 送 Email（通知申請人結果）

這條路徑的端到端測試（假 n8n、假 SMTP）在 `apps/api/tests/test_app_events_e2e.py`。

**payload 只放摘要**：不含文件內容、對話與需求原文、模型輸出、錯誤訊息全文、應用的正式資料。
流程需要細節時要經平台 API 取得並受權限控管（ADR-0004）。

### HTTP 請求格式

```
POST /webhook/jb-one-events
Content-Type: application/json; charset=utf-8
X-JB-Event-Id: 8a6f0c1e-…          ← 冪等鍵（與 body.event_id 相同）
X-JB-Event-Type: specification.confirmed
X-JB-Timestamp: 1766649600          ← 送出當下的 Unix 秒數（每次重送都不同）
X-JB-Signature: sha256=<hex>

{"actor_user_id":"…","data":{…},"event_id":"8a6f0c1e-…","event_type":"specification.confirmed","occurred_at":"2026-12-25T08:00:00+00:00","project_id":"…","schema_version":1}
```

- body 是穩定序列化（key 排序、無空白、不跳脫非 ASCII），**同一個事件每次重送 body 完全相同**；
  只有 `X-JB-Timestamp` 與 `X-JB-Signature` 會變。
- 簽章：`hex = HMAC-SHA256(N8N_WEBHOOK_SECRET, X-JB-Timestamp + "." + 原始 body)`。
  接收端用原始 body 計算、以常數時間比對、拒絕時間差超過 300 秒的請求。
- 固定向量（可在 n8n Code 節點自行比對）：secret＝32 個 `k`、timestamp＝`1700000000`、
  body＝`{"event_id":"00000000-0000-0000-0000-000000000001"}`，
  與 `apps/api/tests/test_event_delivery.py::test_signature_matches_reference_vector` 相同。

### 回應與重試

| n8n 回應 | 平台處理 |
|---|---|
| 2xx | delivered |
| 5xx、404（webhook 尚未註冊：重啟中或流程停用）、408、425、429（尊重 `Retry-After`）、逾時、連線失敗 | 退避重試：第 n 次失敗後等 `AUTOMATION_RETRY_BASE_SECONDS × 2^(n-1)` 秒，上限 `AUTOMATION_RETRY_MAX_SECONDS` |
| 其他 4xx（400、**401 驗章失敗**、403、413、422…） | failed，不再重試 |

連續失敗達 `AUTOMATION_ALERT_FAILURE_THRESHOLD` 次（預設 5）或持續 `AUTOMATION_ALERT_AFTER_SECONDS` 秒
（預設 300）寫一筆稽核 `automation.delivery_failed`（同一段異常只寫一次），恢復後寫
`automation.delivery_recovered`。設定 `AUTOMATION_ALERT_CONNECTION_ID`（smtp 或 teams_webhook 連線）後，
告警同時寄 Email／Teams 給具 `automation.manage` 的使用者（#63，見「平台節點套件 › 投遞告警」）。

failed 的事件要人工處理（例如修正 secret 後）才會再送，目前沒有介面，用 SQL：

```sql
UPDATE event_outbox SET status = 'pending', next_attempt_at = now(), last_error = NULL
WHERE status = 'failed' AND occurred_at > now() - interval '1 day';
```

## 驗章範例流程

`workflows/jb-one-event-receiver.json`：

1. **平台事件 Webhook**（POST `/webhook/jb-one-events`，Raw Body，回應交給 Respond to Webhook 節點）
2. **驗章與去重**（Code 節點）：用 `crypto` 驗 `X-JB-Signature` 與時間差、比對 header 與 body 的事件 ID，
   並查 workflow static data 判斷這個事件 ID 是否處理過。secret 不從環境變數讀（n8n 關閉了 Code 節點讀
   環境變數），而是 `n8n-import` 匯入時把 `N8N_WEBHOOK_SECRET` 套進節點裡的佔位字串
   `__JB_ONE_WEBHOOK_SECRET__`；沒套入時一律回 401。
   取不到 Raw Body 時改用解析後的 JSON 重新序列化（平台的序列化規則讓兩者 bytes 相同）。
3. 簽章不符 → **回 401**；已處理過 → 回 200（`duplicate: true`，不再往下做）；
   其他 → **處理事件**（NoOp，在這裡接後續節點）→ **記錄已處理**（處理成功後才把事件 ID 記進 static data，
   最多 1000 個；中途失敗時 n8n 回 500、平台重送，不會被誤判為重複）→ 回 200。
   static data 去重只是示範，正式流程請用自己的資料表，在處理完成的同一步寫入冪等鍵。

兩個 Code 節點的 JavaScript 已在本機用 Node 對 Python 簽出的請求驗過（Raw Body 與重新序列化兩條路都
通過、簽章錯回「簽章不符」、佔位字串沒套入時拒絕、記錄後同一事件第二次標為 duplicate），但 n8n 執行
環境本身需要 owner 在真 compose 上確認。

### 匯入方式

**compose（自動）**：`docker compose up` 的順序是 `n8n-db-init`（建 Role 與 schema）→ `n8n-import`
→ `n8n`。`n8n-import` 執行 `import.sh`：檢查 secret 格式（至少 32 字元、只能英數字與 `- _`）、把它套進
JSON 的暫存複本、`n8n import:workflow` 匯入，再 `n8n update:workflow --id=jbOneEventRecv01 --active=true`
啟用。冪等，每次 up 都會覆寫成 repo 裡的版本並重新套入 secret（在 n8n 介面改的會被蓋掉；平台是流程
定義的唯一真實來源）。換 secret 後 `docker compose up -d` 就會更新。

**手動（自動匯入失敗時）**：把 JSON 裡的 `__JB_ONE_WEBHOOK_SECRET__` 換成 `N8N_WEBHOOK_SECRET` 的值
（不要把換過的檔案存回 repo）→ 經平台打開 n8n 編輯器 → Workflows › Import from File → 右上角 Active 打開。

## 平台管理的自動化流程（#62）

自動化中心（`/automation/flows`）建立的流程，定義存在平台（版本化），**啟用時由平台推送到 n8n**
（n8n REST API，需要 `N8N_API_KEY`）。上面的驗章範例流程（`jb-one-event-receiver.json`）不受影響，
照舊接收廣播事件。

### webhook path 與事件副本

- 每條流程有自己的 webhook：`/webhook/jb-one-flows/{flow_id}`。啟用時平台把定義裡**唯一的觸發節點**
  （`n8n-nodes-base.webhook` 或 `n8n-nodes-jb-one.jbOneEventTrigger`）的 `parameters.path` 改寫成
  `jb-one-flows/{flow_id}`、`httpMethod` 改成 `POST`、`webhookId` 設成流程 ID；定義裡原本寫的 path 不會生效。
- 平台寫事件時，除了廣播事件（送 `jb-one-events`），還會為同 Project、同觸發型別、啟用中的每條流程各寫一筆
  **副本**，投遞到該流程的 webhook。副本的事件 ID 和廣播不同，`data` 多 `flow_id` 與 `source_event_id`
  （原廣播事件的 ID）；格式、簽章、重試規則與上面完全相同。
- `schedule.tick` 與「重跑」只有副本。重跑的副本是新事件 ID，`data` 多 `rerun_of_event_id`（或排程型的
  `rerun_of_run_id`）。

### 啟用、停用與覆寫

- **啟用**：平台用目前版本組 workflow（名稱 `jb-one｜{專案}｜{流程}`；丟掉節點的 credentials；設定只保留
  executionOrder、timezone、executionTimeout、saveData* 等）→ 已推送過就 `PUT /api/v1/workflows/{id}`
  （n8n 找不到就重新建立）否則 `POST` → `activate`。**每次啟用都會用平台的版本覆寫 n8n 裡的 workflow**，
  在 n8n 介面直接改的內容會被蓋掉；要改流程請在平台存新版本再「重新啟用」。
- **停用**：平台先停（不再送事件、未送出的副本改 failed），再盡力呼叫 n8n deactivate；n8n 失敗時平台照樣
  停用並提示。反過來，**在 n8n 介面停用 workflow 不會同步回平台**（平台仍顯示啟用中，事件會投遞失敗並
  退避重試），請一律從平台停用。
- 平台的白名單只允許少數節點型別（見 `GET /api/v1/automation/catalog`）。Code 節點在白名單內，可以發任意
  HTTP 請求，這是已知風險（`docs/SECURITY.md`）。

### 三個佔位字串

定義裡任何字串值中的佔位字串，推送時才由平台替換（資料庫只存佔位，不存真值）：

| 佔位 | 換成 |
|---|---|
| `__JB_ONE_WEBHOOK_SECRET__` | `N8N_WEBHOOK_SECRET`（驗章、回報簽章用）。平台沒有設定 secret 時保留原字串，驗章一律失敗（fail-closed） |
| `__JB_ONE_FLOW_ID__` | 這條流程的 ID |
| `__JB_ONE_INTERNAL_SECRET__` | `INTERNAL_SERVICE_SECRET`（平台節點呼叫內部 API 的簽章金鑰，#63）。沒設定時保留原字串，節點拒絕送出 |

**平台節點的這三個參數要在定義裡明確寫出來**（`secret`、`internalSecret`、`flowId`）：n8n 對沒寫的參數用節點的
預設值，預設值雖然也是佔位字串，但不在定義裡就不會被平台替換。示範流程 `jb-one-spec-confirmed-notify.json` 可以照抄。

流程的觸發節點後面請接一個和範例流程相同的驗章 Code 節點（複製 `jb-one-event-receiver.json` 的
「驗章與去重」，secret 寫佔位字串）。

### 回報執行結果

流程跑完（或失敗）時回報給平台，平台記成執行紀錄（`POST /api/v1/automation/runs/report`，簽章規則與事件
相同）。範例 Code 節點（放在流程最後；觸發節點名稱改成你的）：

```js
const crypto = require('crypto');
const secret = '__JB_ONE_WEBHOOK_SECRET__';
const event = $('收事件').first().json.body;          // 觸發節點收到的事件 body
const payload = {
  flow_id: event.data.flow_id,                         // 副本與 schedule.tick 都有
  event_id: event.event_id,
  n8n_execution_id: String($execution.id),
  status: 'succeeded',                                  // 錯誤分支改成 'failed' 並帶 error
  // error: $json.error?.message,
};
const raw = JSON.stringify(payload);
const timestamp = String(Math.floor(Date.now() / 1000));
const signature = 'sha256=' + crypto.createHmac('sha256', secret).update(`${timestamp}.${raw}`).digest('hex');
await this.helpers.httpRequest({
  method: 'POST',
  url: 'http://api:8000/api/v1/automation/runs/report',
  headers: { 'Content-Type': 'application/json', 'X-JB-Timestamp': timestamp, 'X-JB-Signature': signature },
  body: raw,
});
return $input.all();
```

- 簽的是**送出的原始字串**，所以 body 要傳字串（不要讓 n8n 重新序列化物件）。
- 失敗回報：可能失敗的節點設 `onError: continueErrorOutput`（Settings › On Error › Continue (using error
  output)），錯誤輸出接一個同樣的回報節點、`status: 'failed'`、`error` 帶錯誤訊息（平台存前 2000 字）。
- 同一個 `n8n_execution_id` 可以先報 `running` 再報 `succeeded`／`failed`，平台更新同一筆；晚到的 `running`
  不會蓋掉終態。
- 以上 JavaScript 沒有在真 n8n 上跑過（`this.helpers.httpRequest` 在 Code 節點的行為、`$execution.id` 的型別），
  需要 owner 驗證。

### AI 產生的流程（P6-g2 #72）

Workflow Agent（A08）的 `automation` 階段會依需求產生自動化流程**草稿**（`source=agent`、`draft`，不啟用、不同步 n8n；
ADR-0022）。Agent 不寫 n8n JSON，只交流程規格，平台（`apps/agent-engine/jb_one_agents/agents/workflow/automation/compile.py`，
純函式、結果固定）編成上面「平台管理的自動化流程」的定義格式：

- **Agent 只用 6 種節點**：收件人解析、送 Email、送 Teams、呼叫外部連線（呼叫或匯出應用報表）、等待（`n8n-nodes-base.wait`）、
  IF（`n8n-nodes-base.if`）。比平台的 `ALLOWED_NODE_TYPES` 窄：**不能用 Code 節點**（可以發任意 HTTP 請求）、Webhook、Set、
  Merge、Switch。提交時驗一次，寫入草稿前平台再用 `validate_definition` 與「編譯得出的節點型別」驗一次（兩層白名單）。
- **平台編譯時補上**：觸發節點「平台事件觸發」（path `jb-one-event`，secret 佔位）；`record.*`／`approval.*` 事件另加一個
  「篩選事件」IF（只放行規格指定的實體 `data.entity.code` 與環境 `data.environment`，預設只處理 `production`，不符合的事件
  就此結束、不回報執行結果）；每個葉節點接到「回報執行結果」。平台節點需要的 `baseUrl`、`internalSecret`、`secret`、`flowId`
  都寫成明確的佔位字串，模型不寫、也不能寫。
- **外部連線用佔位**：Agent 不知道連線 ID，送 Email／Teams／呼叫外部 API 的節點寫 `connectionId: "__JB_ONE_CONNECTION_<KEY>__"`
  （`<KEY>` 是規格裡連線 key 的大寫，例如 `__JB_ONE_CONNECTION_SMTP_MAIN__`）。這個佔位**不是**上面三個由推送時替換的佔位字串：
  它在 Project Owner「確認啟用」（`POST /automation-flows/{id}/confirm`，工作區右欄「自動化流程草稿」）時就換成連線 ID 並產新版本，
  還有佔位的流程不能啟用（`POST /activate` 回 409 `AUTOMATION_CONNECTION_REQUIRED`）。連線要是啟用中、允許這個 Project、類型
  相符（`smtp`／`teams_webhook`／`http`）；選單只顯示連線的名稱與 ID。匯出報表的節點不需要連線（`reportExport` 用平台內部介面）。
- **收件人只用規則**：申請人、部門主管、目前簽核人（只限應用事件）、專案角色、DSL 的應用角色；不能指定個別使用者或寫死 Email。
- **版本與修改**：同一個 Agent 流程代碼（`agent_key`）再次產生時，定義或觸發有變才產新版本；啟用中的流程不改觸發事件型別與 cron，
  新版本要按「啟用新版本」才會推送。

編出來的 **IF（`typeVersion` 2，`conditions.conditions[]` 用 `leftValue`／`rightValue`／`operator`）與 Wait（`typeVersion` 1.1，
`resume=timeInterval`，`amount`／`unit`）的參數格式沒有在真的 n8n 上跑過**，單元測試只驗結構；要 owner 在真環境確認（見下方
「owner 驗證」第 8 項）。

## 平台節點套件（#63）

`nodes/` 是 n8n community node 套件 `n8n-nodes-jb-one`。**節點只負責呼叫平台**：收件人解析、通知版型、寄送、外部連線
的憑證都在平台，SMTP 密碼、Teams Webhook URL、HTTP API key 不會出現在 n8n（沒有 n8n credential）。

### 六個節點

| 節點（型別） | 作用 | 主要參數 | 呼叫平台 |
|---|---|---|---|
| 平台事件觸發（`n8n-nodes-jb-one.jbOneEventTrigger`） | Webhook 觸發；驗 `X-JB-Signature`／`X-JB-Timestamp`（±300 秒、常數時間比對、header 與 body 的事件 ID 一致），不符回 401；事件 ID 去重（node 層級 static data，最多 1000 個，重複回 200 `duplicate: true` 不觸發）。輸出＝事件 envelope＋`flow_id` | `path`（啟用時平台改寫成 `jb-one-flows/{flow_id}`；`isFullPath`）、`secret`＝`__JB_ONE_WEBHOOK_SECRET__` | — |
| 收件人解析（`.jbOneRecipients`） | 規則：申請人（應用事件是 `data.applicant_id`，其他事件是觸發者）、部門主管、指定角色（`project:owner`／`project:member`／平台角色代碼）、指定使用者、目前簽核人（只能用在應用事件；平台經 runtime 查這張單**當下**還在等的核准人，runtime 連不上時 503、節點丟錯）、應用角色（P6-e：`applicationCode`＋`appEnvironment`＋`roleCode`，擁有這個應用 DSL 角色的人，例如主管群；任何事件都能用）。輸出每位收件人一個 item：`{recipient: {user_id, display_name, email, channels, visibility}, payload, event_id, event_type, project_id, flow_id}`；沒有收件人時 0 個 item（後面的節點不會執行） | `rules`、`channels` | `POST /api/v1/automation/recipients/resolve` |
| 送 Email（`.jbOneSendEmail`） | 每個收件人 item：`channels` 不含 email → `skipped`；否則先 render 再 send。有失敗時節點丟錯（走錯誤分支）。`attachments`（P6-e，報表附件 ID，例如 `={{ $json.attachments }}`）：附件只能寄給匯出時的檢視者本人，收件地址用平台帳號的 email | `connectionId`（smtp 連線）、`attachments` | `POST /api/v1/notifications/render`、`/send` |
| 送 Teams（`.jbOneSendTeams`） | 整批只送一次（Incoming Webhook 是頻道）：所有收件人都看得到 Project 才用完整內容，否則用受限內容；卡片列出通知對象 | `connectionId`（teams_webhook 連線） | 同上 |
| 呼叫外部連線（`.jbOneExternalCall`） | 操作「呼叫外部連線」（預設）：平台解出憑證、代為發出 HTTP 請求，回 `{status_code, ok, content_type, body, truncated}`。只支援 http 連線，資料庫類型回「不支援」。操作「匯出應用報表」（P6-e）：平台以 `userId`（預設 `={{ $json.recipient.user_id }}`）的權限匯出應用報表並暫存成附件，輸出＝輸入 item 加 `attachments: [附件 ID]`、`report_export`；這位使用者看不到報表時**不輸出這個 item**（不會寄給他） | 呼叫：`connectionId`、`method`、`path`、`query`（JSON）、`body`（JSON）；匯出：`applicationCode`、`appEnvironment`、`report`、`format`（xlsx／pdf）、`range`、`departmentId`、`userId`；兩者都有 `projectId`（預設 `={{ $json.project_id }}`） | 呼叫：`POST /api/v1/integrations/connections/{id}/invoke`；匯出：`POST /api/v1/automation/reports/export` |
| 回報執行結果（`.jbOneReportRun`） | 回報執行紀錄（自動帶 `$execution.id`），items 原樣往下傳 | `status`、`error`、`secret`、`flowId`＝`__JB_ONE_FLOW_ID__`、`eventId` | `POST /api/v1/automation/runs/report`（webhook 簽章，不是內部簽章） |

呼叫平台的節點都有 `baseUrl`（預設 `http://api:8000`）與 `internalSecret`（`__JB_ONE_INTERNAL_SECRET__`）。內部簽章：
`X-JB-Internal-Timestamp`、`X-JB-Internal-Signature = hex(HMAC_SHA256(INTERNAL_SERVICE_SECRET, "{timestamp}.{METHOD}.{path}.{sha256(body)}"))`
（細節見 `docs/API_SPEC.md`〈通知與平台節點〉）。節點只用 Node 內建 `crypto` 與 n8n 傳入的 `this.helpers.httpRequest`，
執行期零相依（`n8n-workflow` 只用型別）。

### 安裝（compose）

`docker compose up` 的順序：`n8n-db-init` → `n8n-nodes-build` → `n8n-import` → `n8n`。

- `n8n-nodes-build`（n8n 同一個 image、uid 1000）執行 `build-nodes.sh`：把唯讀掛載的 `nodes/` 複製到暫存目錄 →
  `npm ci` → `npm run build` → 把 `package.json` 與 `dist/` 放到 n8n-data volume 的
  `/home/node/.n8n/nodes/node_modules/n8n-nodes-jb-one`。冪等，每次 up 重新 build；**需要連 npm registry**。
- 為什麼不是 `N8N_CUSTOM_EXTENSIONS`：n8n 1.123 從自訂目錄載入的節點型別一律是 `CUSTOM.<name>`（已對照 n8n 原始碼的
  `CustomDirectoryLoader`），和平台白名單的 `n8n-nodes-jb-one.<name>` 對不上；社群節點目錄（`~/.n8n/nodes/node_modules`）
  才會用 `package.json` 的 name 當前綴。`N8N_COMMUNITY_PACKAGES_ENABLED` 必須維持預設 true。
- 離線環境：在有網路的機器 `cd integrations/n8n/nodes && npm ci && npm run build`，再把 `package.json`、`dist/` 複製進
  volume 的同一個路徑，並把 `n8n-nodes-build` 從 compose 拿掉（或改成只複製）。

開發：

```bash
cd integrations/n8n/nodes
npm ci && npm run lint && npm run build && npm test   # Jest：簽章固定向量、驗章與去重、各節點送出的請求格式
```

### 示範流程：文件確認 → 通知 Project Owner

`workflows/jb-one-spec-confirmed-notify.json`：平台事件觸發（`specification.confirmed`）→ 收件人解析
（`role: project:owner`、只要 Email）→ 送 Email → 回報執行結果。

1. 在「自動化中心 › API 整合」建一條 **smtp** 連線，允許的 Project 勾選要示範的 Project，記下連線 ID。
2. seed 寫進平台（草稿，`source=manual`；同名已存在不覆寫）：
   ```bash
   docker compose run --rm -e SEED_DEMO_FLOW_PROJECT_ID=<project_id> \
     -e SEED_DEMO_FLOW_SMTP_CONNECTION_ID=<smtp 連線 ID> api python /srv/database/seeds/seed.py
   ```
   沒給 SMTP 連線 ID 時定義裡留 `__JB_ONE_SMTP_CONNECTION_ID__`，要在流程詳情「儲存新版本」填入。
3. IT Admin 在自動化中心打開這條流程 →「啟用」（推送到 n8n，需要 `N8N_API_KEY`、`INTERNAL_SERVICE_SECRET`）。
4. 在該 Project 確認一份規格文件 → owner 收到信 → 流程詳情出現一筆成功的執行紀錄。

已知限制：收件人解析沒有任何收件人（例如 owner 關掉了 Email）時，後面的節點不會執行，也就不會回報執行結果
（執行紀錄停在排隊中）；需要的話把「回報執行結果」另外接在觸發節點後面。

### 示範流程：排程寄送報表給主管（P6-e #66）

`workflows/jb-one-scheduled-report.json`：平台事件觸發（`schedule.tick`，建議 cron `0 8 1 * *`＝每月 1 日 08:00，Asia/Taipei）
→ 收件人解析（應用角色 `manager`、只要 Email）→ 匯出報表（呼叫外部連線節點的「匯出應用報表」：`requests_by_department`、
Excel、上個月）→ 送 Email（`attachments: ={{ $json.attachments }}`）→ 回報執行結果。不用 Code 節點。

為什麼「先解析收件人、再逐一匯出」：平台**以每位收件人自己的身分**匯出（manager 的資料列範圍是本部門，所以每位主管
收到的是自己部門的數字），看不到這份報表的人不寄。用某一個人的身分匯出一份寄給所有人，會讓人收到權限外的資料。

1. 應用要有報表（MVP 範例應用有 `requests_by_department`、`monthly_trend`、`closed_requests`），已發布到正式環境
   （要用測試環境就把兩個節點的「應用環境」改成測試環境），manager 角色已指派給主管。
2. 「自動化中心 › API 整合」建一條 **smtp** 連線，允許的 Project 勾選應用所屬的 Project。
3. 把 JSON 裡的 `__JB_ONE_APP_CODE__` 換成應用代碼、`__JB_ONE_SMTP_CONNECTION_ID__` 換成 smtp 連線 ID（其他三個佔位字串
   由平台啟用時替換，不要改）。
4. 「自動化中心 › 新增流程」：觸發型別 `schedule.tick`、cron `0 8 1 * *`、定義貼上改好的 JSON（或
   `POST /api/v1/automation/flows` 帶 `{name, trigger_event_type: "schedule.tick", cron, definition}`）→ 啟用。
5. 要立即試跑：流程詳情「重跑」（排程型會發一次新的 `schedule.tick`）。每位主管收到一封信，附件是他自己權限內的 Excel；
   流程執行紀錄成功、稽核 `report.exported` 每位主管一筆。

附件暫存在 Redis，保留 `REPORT_ATTACHMENT_TTL_SECONDS`（預設 1 小時）；匯出與寄送之間隔太久（例如流程卡住）會 404，重跑即可。
日期區間以 Asia/Taipei 的日曆計算；`range` 留「報表預設」時用 DSL 的 `default_range`。

端到端測試（假 n8n 照這份 JSON 的節點參數執行、假 SMTP 收信）：`apps/api/tests/test_scheduled_report_e2e.py`。
已知限制：沒有任何收件人（或每個人都看不到報表）時後面的節點不會執行，也就不會回報執行結果。

### 投遞告警

設定 `AUTOMATION_ALERT_CONNECTION_ID`（smtp 或 teams_webhook 連線的 ID）後，事件投遞連續失敗寫稽核
`automation.delivery_failed` 的同時，`event-dispatcher` 寄 Email（每人一封）或送 Teams（一則）給所有具
`automation.manage` 的使用者（System Admin、IT Admin）。系統告警不看通知偏好、不受連線的允許 Project 清單限制；
需要 `INTEGRATIONS_ENCRYPTION_KEY`（compose 已經轉進 `event-dispatcher`）。

### 測試環境改寄

`.env` 設 `NOTIFICATIONS_REDIRECT_TO=qa@example.com`（可多個，逗號分隔）時，所有不在 `NOTIFICATIONS_ALLOWLIST` 的收件人
改寄到測試信箱，信件頂部標示「【測試環境改寄】原收件人：…」；只設 `NOTIFICATIONS_ALLOWLIST`（email 或 `@網域`）時，
白名單外的人不寄。寄送結果都在 `notification_deliveries`。

### owner 驗證（真 n8n／SMTP／Teams）

```bash
docker compose up -d
docker compose logs n8n-nodes-build        # 「已安裝 n8n-nodes-jb-one 到 …」
docker compose logs n8n | grep -i "n8n-nodes-jb-one\|error"
```

1. 經平台打開 n8n 編輯器，新增節點搜尋「jb」或「平台」，應看到六個節點（平台事件觸發、收件人解析、送 Email、送 Teams、
   呼叫外部連線、回報執行結果），型別是 `n8n-nodes-jb-one.*`；「呼叫外部連線」的「操作」切到「匯出應用報表」時只顯示報表的參數。
2. 照上面「示範流程」跑一次：確認信件內容（Project 名稱、事件、重點欄位、開啟連結）、`notification_deliveries` 有一筆 sent、
   流程執行紀錄成功。重送同一個事件（把 outbox 那筆改回 pending）不會再寄一次（觸發節點去重）。
3. 建一條 teams_webhook 連線（測試頻道），把示範流程的「送 Email」換成「送 Teams」存新版本並重新啟用，確認頻道收到
   Adaptive Card、「開啟」按鈕可用。
4. 用「呼叫外部連線」接一個測試用 HTTP API，確認 n8n 執行紀錄裡看不到 API key、對方收到 Authorization header。
5. 告警：設定 `AUTOMATION_ALERT_CONNECTION_ID` 後 `docker compose stop n8n`、確認幾份文件，達門檻後 IT Admin 收到告警信／Teams。
6. 測試環境改寄：設 `NOTIFICATIONS_REDIRECT_TO` 後重做步驟 2，信寄到測試信箱且頂部標示原收件人。
7. 排程寄送報表（P6-e）：照「示範流程：排程寄送報表給主管」建立並重跑一次，確認每位主管收到的 Excel 只有自己部門的資料、
   檔名是中文（`各部門需求統計_YYYYMMDD.xlsx`），n8n 執行紀錄裡看不到檔案內容（只有附件 ID）。
8. AI 產生的流程（P6-g2 #72）：用有簽核與報表的應用（例如 MVP 範例）在工作區描述「請款單逾期三天再提醒一次、每月 1 日寄各部門統計」，
   生成完成後右欄出現流程草稿。對每條流程「確認啟用」（建一條 smtp 連線並允許這個 Project），確認 n8n 能匯入並啟用編出的定義：
   - **IF 節點（`typeVersion` 2）**：「篩選事件」與逾期分支的 IF 在 n8n 編輯器能正常開啟、條件（`data.entity.code`、
     `data.environment`、`data.to_state.code` 等）顯示正確，符合與不符合的事件分別走 true／false。
   - **Wait 節點（`typeVersion` 1.1，`resume=timeInterval`）**：等待分支真的暫停並在時間到後繼續（可把 `amount` 暫時改小，
     例如 1 分鐘）；`n8n` 重啟後等待中的執行仍會恢復。
   - 逾期提醒：送出一張單、等 `approval.overdue`，確認「等待 → 收件人解析（目前簽核人）→ 送 Email」；到時候已簽完就沒有收件人、不寄。
   - 流程執行紀錄成功；`Code` 節點不會出現在任何 AI 產生的流程裡。

需要在真環境確認的疑點（單元測試是用假的 n8n context）：Webhook 的 `rawBody` 是否一定是 Buffer（取不到會用
`JSON.stringify(body)` 重算，平台的序列化規則讓兩者相同）；`getWorkflowStaticData('node')` 在 webhook 回應前寫入、
n8n 何時存檔；`this.helpers.httpRequest` 送字串 body 時是否原樣送出（簽章依賴原始 bytes）；節點 icon 是否正確顯示。

## compose 的 n8n 服務

| 項目 | 設定 | 理由 |
|---|---|---|
| image | `n8nio/n8n:1.123.112` | 1.x 維護線的最新修補版：1.123 是 2025-12-01 發布的最後一個 1.x minor，之後只出修補版（本版 2026-12-23）。2.x 有破壞性變更（Code 節點預設 task runner、環境變數存取預設關閉等），升級另開票評估 |
| 網路 | 只在 compose 內部網路，基底與 prod 不開 port | 開發 override 綁 `127.0.0.1:5678` 方便看 webhook 與 `/healthz` |
| 資料 | 平台 PostgreSQL 同一個資料庫的 `n8n` schema（`DB_POSTGRESDB_SCHEMA=n8n`），以受限 Role `N8N_DB_USER`（預設 `n8n`）連線 | `n8n-db-init` 每次 up 建立／同步：Role 不能建 Role、不能建資料庫、在 public 沒有任何權限，只擁有 `n8n` schema（另有資料庫層級的 `CREATE`，n8n 啟動時需要）；平台的超級使用者帳密只在這個一次性容器裡。一起備份、不必另建資料庫；Alembic 只比對 public |
| 使用者 | `1000:1000`（image 內建的 node） | 非 root；不掛 Docker socket、不用 privileged、`cap_drop: ALL`、`no-new-privileges` |
| 金鑰 | `N8N_ENCRYPTION_KEY`、`N8N_DB_PASSWORD`、`N8N_WEBHOOK_SECRET` 由 `.env` 注入，缺值拒絕啟動 | webhook secret 只給一次性的 `n8n-import`（套進驗章節點），n8n 主容器沒有這個變數 |
| Code 節點 | `N8N_BLOCK_ENV_ACCESS_IN_NODE=true`、`NODE_FUNCTION_ALLOW_BUILTIN=crypto` | 能編輯流程的人讀不到容器的環境變數（DB 密碼、加密金鑰）；驗章只需要 crypto |
| 編輯器路徑 | `N8N_PATH=/api/v1/automation/n8n/`、`N8N_EDITOR_BASE_URL` | 平台反向代理掛在這個路徑；代理會去掉前綴再轉給 n8n |
| 推播 | `N8N_PUSH_BACKEND=sse` | 平台代理不支援 WebSocket |
| 對外連線 | 關閉遙測、版本通知、範本庫、個人化問卷 | On-Premise，不連 n8n 官方服務 |
| 平台節點 | `n8n-nodes-build` 裝在 n8n-data 的 `nodes/node_modules/n8n-nodes-jb-one`（社群節點目錄） | 節點型別前綴要是 `n8n-nodes-jb-one`（白名單）；`N8N_CUSTOM_EXTENSIONS` 會變成 `CUSTOM.*` |
| healthcheck | `GET /healthz/readiness`（含資料庫） | |
| 執行紀錄 | 保留 14 天（`EXECUTIONS_DATA_MAX_AGE=336`） | |

## n8n 編輯器（反向代理）

只有 `automation.manage`（System Admin、IT Admin）能開：

1. 前端呼叫 `POST /api/v1/automation/editor-session` → `{url, expires_in: 60}`；
2. 瀏覽器整頁打開 `url`（`/api/v1/automation/n8n/?jb_ticket=…`）→ API 設 session cookie 後 303 到編輯器；
3. 第一次會看到 n8n 自己的 owner 設定／登入畫面（n8n 1.x 不能關閉自己的帳號系統）。

限制與注意：

- 不支援 WebSocket（已改用 SSE 推播）。
- 每個請求都重新檢查平台權限；角色被拿掉立刻 403、帳號停用 401。
- 代理與平台 API 同一個 origin：n8n 前端程式碼在 API origin 執行。這是第一版的取捨，Nginx 建好後
  應改成獨立子網域並以 `auth_request` 驗證（見 `docs/SECURITY.md`）。
- n8n 的 webhook 不經代理對外；平台以內部位址 `http://n8n:5678/webhook/…` 呼叫（流程副本送
  `{N8N_INTERNAL_URL}/webhook/jb-one-flows/{flow_id}`）。

## owner 驗證（真 compose）

```bash
cp .env.example .env          # 改 N8N_ENCRYPTION_KEY、N8N_DB_PASSWORD、N8N_WEBHOOK_SECRET 等
make up && make migrate && make seed
docker compose ps             # n8n、event-dispatcher healthy；n8n-db-init、n8n-import exited (0)
docker compose logs n8n-db-init n8n-import
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:5678/webhook/jb-one-events \
  -H 'Content-Type: application/json' -d '{}'      # 沒有簽章 → 401
```

接著在平台確認一份文件，`docker compose logs event-dispatcher` 應看到 `automation_event_delivered`，
n8n 的 Executions 有一筆成功執行；`docker compose stop n8n` 後再確認一份文件，事件留在 pending、
`docker compose start n8n` 後自動補投。
