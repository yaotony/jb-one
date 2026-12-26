"""確認文件閘門（#86）：需求分析之後、Metadata 階段之前，等 Project Owner 或發起人 continue。

- worker：需求分析成功、下一個要跑的不是需求分析，而且父任務還沒 continue 時，不再往下跑，
  父任務 `running → waiting_user`（`result.waiting_reason=confirm_documents`、`documents_version`、
  `documents`），對話出現「請確認文件後開始生成應用」。
- api：`POST /ai/tasks/{id}/continue` 檢查權限（專案 Owner 或發起人）與這一版六份文件都已確認後，
  在 `parent.input[CONTINUE_INPUT_KEY]` 記下 continue 的時間、操作者與文件版本，父任務
  `waiting_user → queued` 交給 worker；之後 worker 就不再停在閘門（重新執行也不會）。
- 閘門期間使用者在對話回覆＝修改需求：api 把需求分析子任務 `succeeded → queued`，worker 重跑、
  產生新版文件後再停回閘門。

沒有 Metadata 階段的舊任務樹（#86 之前建立的）不受閘門影響。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from jb_one_agents.orchestrator.stages import METADATA_STAGE_KEYS

DOCUMENTS_WAITING_REASON = "confirm_documents"
# parent.input 的鍵：{"at": ISO 時間, "by": 使用者 id, "documents_version": int}
CONTINUE_INPUT_KEY = "generation_continue"
REQUIREMENT_STAGE = "requirement"


class HasStage(Protocol):
    @property
    def stage(self) -> str | None: ...


def has_metadata_stages(children: Sequence[HasStage]) -> bool:
    """任務樹裡有 Metadata 階段（#86 之後建立的任務樹）。"""
    return any(child.stage in METADATA_STAGE_KEYS for child in children)


def is_continued(parent_input: Mapping[str, Any] | None) -> bool:
    return bool((parent_input or {}).get(CONTINUE_INPUT_KEY))


def documents_gate_pending(
    parent_input: Mapping[str, Any] | None,
    children: Sequence[HasStage],
    upcoming: HasStage | None,
) -> bool:
    """下一個要跑的階段被確認文件閘門擋住：有 Metadata 階段、不是需求分析、還沒 continue。"""
    if upcoming is None or upcoming.stage == REQUIREMENT_STAGE:
        return False
    return has_metadata_stages(children) and not is_continued(parent_input)
