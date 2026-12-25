# Agent 的 prompt、工具與流程都定義在程式碼裡

每個 Agent 的 system prompt、可用工具清單（工具權限）與 LangGraph 流程圖都放在 `apps/agent-engine` 的程式碼裡，用 Git 管理版本，改動要經過 PR、測試與 review。

資料庫的 `agents` 資料表只放執行時可以調整的設定：是否啟用、使用哪個模型、Token 預算、最大重試次數。它用 `code` 對應程式碼裡的 Agent，不存 `system_prompt` 和 `tool_permissions`。

規格書的 `POST /agents`（建立 Agent）拿掉。`PATCH /agents/{id}` 只能修改上述執行設定。

## 考慮過的選項

- **完全放在 DB，IT Admin 可在畫面上建立 Agent、修改 prompt 和工具權限**：工具權限是 Agent 能做什麼的資安邊界，用一個 API 就能放大權限太危險。而且 prompt 改了不會經過任何測試。
- **程式碼定義，但 prompt 可以在 DB 覆寫**：多了一套 prompt 版本管理，還會讓「實際跑的 prompt」和程式碼對不上。等真的有調 prompt 的需求再考慮。

## 後果

- 新增或修改 Agent 都是平台開發工作（開 issue、寫程式、PR），不是後台操作。
- `agent_executions` 要記錄執行當下的 agent-engine 版本（commit），才能追溯當時用了哪一版 prompt。
