"""平台資料庫備份（#46）：每日排程 pg_dump、保留天數清除、手動觸發、還原演練。

- `commands`：外部命令介面 `BackupCommands`（執行 pg_dump、列檔、刪檔）與正式實作 `PgDumpCommands`。
- `testing`：`FakeBackupCommands`，測試不跑真的 pg_dump。
- `service`：`BackupService`，寫 `backup_runs`、失敗寫稽核、成功後清除過期檔案。
- `tasks`：Celery 任務（佇列 `ops`，由 compose 服務 `ops-worker` 消費）；`schedule`：beat 排程。
- `drill`：還原演練（`python -m jb_one_worker.backups drill`），
  由 infrastructure/deployment/restore-drill.sh 呼叫。
"""
