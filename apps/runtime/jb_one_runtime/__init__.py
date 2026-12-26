"""Metadata Runtime（#82）：依 Application DSL 提供應用 manifest、部署與測試資料重設。

- 獨立的 FastAPI 服務（`uvicorn jb_one_runtime.main:create_app --factory --port 8001`）。
- 只用兩個受限的資料庫角色：`runtime`（讀平台身分資料、以 `SET ROLE` 進入應用角色）與
  `runtime_admin`（建立應用 schema 與角色）。不載入平台的 `app.*` 程式碼（測試守住）。
"""
