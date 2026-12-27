"""應用 API 金鑰呼叫紀錄的保留期限（P6-d2 #67）。

`jb_one.ops.purge_api_calls` 每小時刪除超過 `API_CALL_RETENTION_DAYS` 天的 `app_api_calls`
（分批，每批一個交易，見 `app.services.app_api_keys.purge_expired_calls`）。用平台帳號刪；
runtime 只能 INSERT。
"""

from __future__ import annotations

from app.core.ops_config import OpsConfig
from app.services.app_api_keys import purge_expired_calls
from jb_one_worker.runtime import WorkerResources


async def purge_api_calls(resources: WorkerResources, config: OpsConfig) -> int:
    async with resources.session_factory() as session:
        return await purge_expired_calls(session, retention_days=config.api_call_retention_days)
