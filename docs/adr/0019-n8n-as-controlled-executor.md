# n8n 只當受控執行器：流程定義、事件與憑證都由平台掌控

規格書 M07 寫「n8n 負責執行核准的自動化流程」，ADR-0011 又規定簽核在 Metadata Runtime、n8n 只做周邊自動化。Phase 6（P6-a～P6-c、#69、#62、#63）把這句話落成下面的邊界：**n8n 只是一個可以被關掉、被重建、被覆寫的執行器**，所有需要治理的東西（流程定義、版本、啟用核准、事件、憑證、收件人、排程、稽核）都在平台，n8n 掉了或被人亂改，平台的狀態與資料都不受影響。

## 決定

1. **平台保管流程定義，是唯一真實來源。** 自動化流程（`automation_flows`、`automation_flow_versions`）的定義存在平台資料庫，每次改動產生新版本。**啟用時**平台用 n8n REST API 把目前版本推送過去，已有 n8n workflow 就整份覆寫（`PUT`），所以在 n8n 編輯器裡人工改的內容會在下次啟用時被蓋掉；n8n 的改動不會同步回平台，在 n8n 介面直接停用也不會同步回平台。推送時丟掉節點的 `credentials`，只送 `name`、`nodes`、`connections`、`settings`。
2. **事件只由平台的 outbox 送出。** 業務事件在觸發它的交易裡寫進 `event_outbox`（業務 rollback 事件一起消失），由獨立的投遞程序（`event-dispatcher`）以 at-least-once 簽章（HMAC-SHA256）送到 n8n；n8n 不輪詢平台資料庫、業務程式也不同步呼叫 n8n。事件帶唯一 ID，n8n 端依事件 ID 去重（冪等）。n8n 停機時業務照常成功，事件留在 outbox，恢復後補投。排程也由平台發（投遞程序每 30 秒檢查到期的 cron、發 `schedule.tick`），不用 n8n 的 cron 節點，也不另跑 Celery beat。
3. **每條流程有獨立的 webhook。** 一個事件寫進 outbox 時，平台除了廣播事件，另為每條訂閱它且 active 的流程各寫一筆副本（`target_flow_id`），啟用時把流程的觸發節點 path 改寫成 `jb-one-flows/{flow_id}`。每條流程的投遞、重試、失敗、重跑各自獨立，停用一條不影響其他。
4. **n8n 不保存業務狀態。** 簽核狀態、文件、任務都在平台資料庫；事件 payload 只放 ID、名稱、狀態等摘要，n8n 要細節只能經平台 API（受權限控管）。n8n 自己的資料放在平台 PostgreSQL 的 `n8n` schema，以受限 Role 連線，在 `public` 沒有任何權限。n8n 的執行結果由流程以簽章回報給平台（`POST /automation/runs/report`），平台的 `automation_flow_runs` 才是執行紀錄的依據。
5. **n8n 不碰憑證。** 平台提供一組 n8n 節點（`n8n-nodes-jb-one`：事件觸發、收件人解析、送 Email、送 Teams、呼叫外部連線、回報執行結果），節點只以內部簽章呼叫平台 API；SMTP 密碼、Teams Webhook URL、外部系統的 API key 都在平台解密並代為發出，n8n 的 credential、流程定義與執行紀錄都看不到。收件人解析、通知版型與測試環境改寄也在平台。流程只能用白名單內的節點（`ALLOWED_NODE_TYPES`：n8n 內建的邏輯節點與平台節點），不允許 HTTP Request、Execute Command、資料庫節點等。
6. **停用以平台為準。** 停用時平台先把狀態改成 disabled、清排程、把這條流程未送出的副本事件改 failed，commit 之後才盡力呼叫 n8n deactivate；n8n 失敗仍然停用成功（回 `n8n_synced=false`），因為平台已不會再送事件給它。啟用則相反：推送與 activate 都成功才改 active，失敗回 502、狀態不變。
7. **n8n 編輯器只給管理者，經平台反向代理。** 只有 `automation.manage`（System Admin、IT Admin）能經 `/api/v1/automation/n8n/*` 開啟；一般使用者與 Project 成員透過平台的自動化中心操作流程，不接觸 n8n 介面。n8n 只在 compose 內部網路，不對外開 port。

## 考慮過的選項

- **讓 n8n 成為流程的真實來源，平台只做權限檢查**（照規格 M07 的字面）：流程的版本、啟用核准與稽核要在 n8n 與平台兩邊對帳，人在 n8n 裡改了什麼平台不知道，「啟用要 Project Owner 確認」（ADR-0008 的精神）也能被繞過。
- **平台自己寫流程引擎**：不依賴 n8n，但等於重做節點、重試、排程與編輯器；Phase 6 的價值在串接而不在引擎。
- **n8n 直接接業務系統的 webhook、或輪詢資料庫**：業務要同步等 n8n（n8n 掛了簽核跟著掛），或事件在輪詢間隙遺失，也沒有重試與告警的依據。outbox 在同一個交易裡寫，才能保證「業務成功＝事件一定會被投遞」。
- **用 n8n 的 credential 管理 SMTP、Teams 與外部連線**：憑證會散在 n8n 資料庫與流程裡，能開編輯器的人都能看到，也無法套用「連線只允許指定 Project」與稽核。改為平台代發。
- **完全禁止 Code 節點**：最安全，但 P6-a 的驗章範例流程（`jb-one-event-receiver.json`）與 P6-b 的執行回報範例都是用 Code 節點寫的；P6-c 的平台節點（事件觸發、回報執行結果）已能取代這兩個用途，Code 保留只為相容這些範例、既有流程與管理者的特殊需求。

## 後果

- 平台 API 與資料表要負責流程治理（`automation_flows`、版本、執行紀錄、稽核），n8n 壞了或換版本不會遺失流程：重新啟用即可重建。重建 n8n（清掉 `n8n` schema）之後，所有 active 流程要重新啟用才會回到 n8n。
- 一律從平台啟停流程；在 n8n 介面直接停用 workflow 平台不知道，副本事件會投遞失敗（404）並退避重試，直到有人在平台停用（風險表已記錄）。
- n8n 版本固定在 1.x 維護線（`n8nio/n8n:1.123.112`）；n8n 2.x 有破壞性變更，升級另開票評估，升級後要重跑平台節點套件的測試與一次真實啟用。
- **Code 節點的風險與未來限制**：Code 節點在白名單內，能管理流程的人（`automation.manage` 或 Project owner）可以寫程式從 n8n 內部網路發任意 HTTP 請求（連平台 API 或其他內部服務），並看得到啟用時注入的 webhook secret 與內部簽章金鑰；n8n 已關閉 Code 節點的環境變數存取（`N8N_BLOCK_ENV_ACCESS_IN_NODE=true`），但這個風險仍在。平台節點已能取代 Code 的用途，因此後續要限縮：移除白名單中的 Code，或只允許 IT Admin 啟用含 Code 節點的流程，並為每條流程各自衍生金鑰（待 owner 決定，見 `PHASE_6_REPORT.md`）。Workflow Agent（P6-g2）產出的流程**不得**使用 Code 節點。
- **同 origin 風險**：編輯器掛在平台 API 的 origin 底下，n8n 前端若有 XSS 可能以 IT Admin 身分呼叫平台 API；Nginx 建好後改成獨立子網域，並重新評估。
- 簽核仍在 Metadata Runtime（ADR-0011）：`approval.*` 與 `record.*` 事件沿用同一條 outbox 管線（P6-a2，#68）；目前簽核人的收件人規則（`current_approver`）到那時才提供。Phase 3 的簽核引擎（#84）先把事件寫在應用 schema 的 `outbox`，接進平台管線的方式由 #68 決定，但不論哪種，對 n8n 都必須維持「只由平台送出、經 HMAC 簽章」。#68 的決定見 ADR-0021：runtime 在應用交易裡直接寫平台 `event_outbox`，由 event-dispatcher 送出；`current_approver` 經 runtime 內部介面解析。
