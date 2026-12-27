"""白名單動作的註冊表（#57）：固定在程式碼，API 不能新增，只能啟用／停用與調上限。

新增動作：在 `actions/` 寫一個模組（宣告 code、目標類型、前置檢查、執行、驗證、每小時上限），
加進下面的 `ACTIONS`，補測試與 docs/AGENTS_CATALOG.md 的白名單表，走 PR。
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from app.services.remediation.actions.purge_expired_queue import PurgeExpiredQueue
from app.services.remediation.actions.release_temp_attachments import ReleaseTempAttachments
from app.services.remediation.actions.rerun_task import RerunTask
from app.services.remediation.actions.restart_code_service import RestartCodeService
from app.services.remediation.actions.restore_test_environment import RestoreTestEnvironment
from app.services.remediation.base import RemediationAction

ACTIONS: Mapping[str, RemediationAction] = MappingProxyType(
    {
        action.code: action
        for action in (
            RerunTask(),
            PurgeExpiredQueue(),
            ReleaseTempAttachments(),
            # P7-h #60：經 sandbox-worker 重啟服務、經部署服務回復測試環境
            RestartCodeService(),
            RestoreTestEnvironment(),
        )
    }
)


def get_action(code: str) -> RemediationAction | None:
    return ACTIONS.get(code)
