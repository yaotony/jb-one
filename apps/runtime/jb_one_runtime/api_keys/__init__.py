"""應用對外 API 金鑰（P6-d2 #67）：金鑰格式與權限碼、認證、速率限制、呼叫紀錄。

- `codes`：金鑰格式、雜湊、權限碼（`<實體>:<動作>`）與 DSL 的對照；api 建立金鑰時也用它驗證。
- `auth`：資料 API（`entities/{entity}/records`）的金鑰認證，作為平台 access token 之外的身分來源。
- `rate_limit`：Redis 滑動視窗，依金鑰計數。
- `call_log`：每次金鑰呼叫寫 `app_api_calls`（佇列＋背景批次寫入，不拖慢請求）。
"""
