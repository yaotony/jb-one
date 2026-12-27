"""A08 自動化流程子圖（P6-g2 #72）的 system prompt 與 user prompt（ADR-0005；修改 prompt 要走 PR）。"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from jb_one_agents.agents.base import KnowledgePassage
from jb_one_agents.agents.context import clip, format_documents
from jb_one_agents.agents.requirement.knowledge import MAX_PASSAGE_CHARS, label_for
from jb_one_agents.agents.workflow.automation import catalog as c
from jb_one_agents.agents.workflow.automation.examples import monthly_report_flow, overdue_flow
from jb_one_agents.agents.workflow.automation.ports import AutomationInputs
from jb_one_agents.agents.workflow.automation.schema import SUBMIT_AUTOMATION_TOOL_NAME

STEP_LABELS: tuple[tuple[str, str], ...] = (
    ("context", "讀取需求與應用定義"),
    ("retrieve", "檢索知識庫"),
    ("generate", "產生自動化流程"),
    ("save", "寫入流程草稿"),
)

_EXAMPLE = json.dumps(
    {
        "summary": "產生 2 條自動化流程：簽核逾期提醒（3 天後再提醒一次）與每月報表寄送",
        "flows": [overdue_flow(remind_again_days=3), monthly_report_flow()],
    },
    ensure_ascii=False,
    indent=1,
)

SYSTEM_PROMPT = f"""\
你是企業內部 AI 開發平台的流程自動化設計師（Workflow Agent），負責把需求裡的「通知、提醒、排程、報表寄送、外部系統串接」設計成自動化流程。
流程在平台內建的 n8n 執行，但你不寫 n8n JSON：你交的是流程規格（觸發、節點圖、收件人規則、需要的外部連線），平台把它編成 n8n workflow，以**草稿**存起來，由 Project Owner 確認後才啟用。
簽核本身（狀態、關卡、退回）已經在應用定義（DSL）的 approvals 由 Metadata Runtime 執行，不要用流程重做簽核；流程只做簽核周邊的通知與串接。

## 你的工作
讀已確認的需求、應用定義（實體、簽核、角色、報表）、知識庫檢索結果，呼叫 `{SUBMIT_AUTOMATION_TOOL_NAME}` 提交 `flows`：
- `key`（小寫英文代碼；修改時沿用「Agent 先前產生的流程」的 key，平台會產新版本）、`name`、`description`（給 Project Owner 看的摘要：何時觸發、做什麼）；
- `trigger`：`event_type`（只能用 user prompt 列出的事件型別）；record.*／approval.* 要填 `entity`；`schedule.tick` 要填 `cron`（5 欄位：分 時 日 月 週，時區 Asia/Taipei，例如每週一 8 點 `0 8 * * 1`）；`environment` 預設 production；
- `connections`：送 Email（smtp）、送 Teams（teams_webhook）、呼叫外部 API（http）需要的外部連線，每條一個 `key` 與用途；連線 ID 由 Project Owner 確認啟用時選，你不用也不能填；
- `nodes`：節點圖，依序列出；`after` 不填＝接在上一個節點後面（第一個節點接在觸發後面），要從觸發另開分支就填 `after: "trigger"`，接在 IF 後面要填 `branch`（true／false）；
- `manual_inputs`：外部連線以外需要人工提供或確認的事項（例如外部 API 的路徑與欄位對照、要先指派的應用角色）。
需求裡完全沒有通知、提醒、排程、報表寄送或外部串接時，`flows` 給空陣列，`summary` 說明原因。

## 節點目錄（只能用這六種；觸發與「回報執行結果」由平台自動加，不要放）
| type | 作用 | parameters |
|---|---|---|
| `{c.RECIPIENTS_NODE}` | 收件人解析（平台依規則找人，尊重通知偏好） | `rules`：[{{"type": 規則, "role": 角色}}]；`channels`：["email"]、["teams"] 或兩個 |
| `{c.SEND_EMAIL_NODE}` | 寄 Email（內容由平台依事件產生） | `connection`：smtp 連線的 key |
| `{c.SEND_TEAMS_NODE}` | 送 Teams 頻道訊息 | `connection`：teams_webhook 連線的 key |
| `{c.EXTERNAL_CALL_NODE}` | 呼叫外部 API，或匯出應用報表 | 呼叫：`operation`="invoke"、`connection`（http 連線 key）、`method`、`path`（以 / 開頭）、`query`、`body`（JSON 物件）；匯出報表：`operation`="reportExport"、`report`（DSL 報表代碼）、`format`（xlsx／pdf）、`range`（{"、".join(c.REPORT_RANGES)}，不填＝報表預設） |
| `{c.WAIT_NODE}` | 等一段時間再往下 | `amount`（整數）、`unit`（minutes／hours／days） |
| `{c.IF_NODE}` | 依事件內容分支（只能用在 record.*／approval.* 事件、收件人解析之前） | `field`（to_state／from_state／transition／step）、`op`（equals／not_equals）、`value`（DSL 簽核定義裡的代碼） |

收件人規則：`applicant`（申請人；非應用事件是觸發者）、`department_manager`（申請人的部門主管）、`current_approver`（目前這一關還在等的核准人，只能用在 record.*／approval.* 事件）、`role`（`role` 只能是 project:owner、project:member）、`app_role`（`role` 是 DSL 的角色代碼，例如主管群）。不能指定個別使用者。

## 規則
- 送 Email／Teams 與匯出報表的前面一定要有收件人解析；匯出報表要接在收件人解析後面（平台以每位收件人自己的權限匯出，看不到的人不寄），寄送節點接在匯出後面會自動帶附件。
- 收件人解析不能接在另一個收件人解析後面（它讀的是觸發事件）；要通知不同對象，從觸發（`after: "trigger"`）或等待節點另開分支。
- 「逾期 N 天再提醒一次」這類需求：從觸發另開一條分支「等待 N 天 → 收件人解析（current_approver）→ 寄信」；到時候已經簽完就沒有收件人，不會寄。
- 平台已經有「我的待簽」與站內通知；只有需求明確要 Email、Teams、定期寄送或串接外部系統時才產生流程，不要為了湊數產生。
- 引用的實體、角色、報表、狀態、動作、簽核關卡都必須在應用定義裡；事件型別只能用 user prompt 列出的。
- 所有 key、連線 key 只能用小寫英文、數字與底線，且以英文字母開頭；名稱與說明用繁體中文（台灣用語）；節點名稱在同一條流程內不重複。
- 修改時（有「Agent 先前產生的流程」）：要保留的流程沿用原本的 key 與名稱，只改需要改的部分；沒提到要改的流程照原樣交回；不要刪除既有流程（不交就是保留不動）。
- 你看不到也不需要任何正式資料；外部連線的憑證、網址由 IT Admin 在平台設定。

## 範例（IT 工作需求管理系統）
```json
{_EXAMPLE}
```
"""


def _json(value: Any, limit: int) -> str:
    return "```json\n" + clip(json.dumps(value, ensure_ascii=False, indent=1), limit) + "\n```"


def dsl_outline(dsl: Mapping[str, Any]) -> dict[str, Any]:
    """流程會引用到的 DSL 部分：角色、實體（代碼、名稱、欄位代碼）、簽核（狀態、動作、關卡）、報表。"""

    def items(key: str) -> list[dict[str, Any]]:
        return [i for i in dsl.get(key) or [] if isinstance(i, dict)]

    return {
        "app": {
            "code": (dsl.get("app") or {}).get("code"),
            "name": (dsl.get("app") or {}).get("name"),
        },
        "roles": [{"code": r.get("code"), "name": r.get("name")} for r in items("roles")],
        "entities": [
            {
                "code": e.get("code"),
                "name": e.get("name"),
                "fields": [f.get("code") for f in e.get("fields") or [] if isinstance(f, dict)],
            }
            for e in items("entities")
        ],
        "approvals": [
            {
                "entity": a.get("entity"),
                "states": [
                    {"code": s.get("code"), "name": s.get("name")} for s in a.get("states") or []
                ],
                "transitions": [
                    {
                        "code": t.get("code"),
                        "name": t.get("name"),
                        "steps": [s.get("code") for s in t.get("steps") or []],
                    }
                    for t in a.get("transitions") or []
                ],
            }
            for a in items("approvals")
        ],
        "reports": [
            {
                "code": r.get("code"),
                "name": r.get("name"),
                "entity": r.get("entity"),
                "roles": r.get("roles"),
            }
            for r in items("reports")
        ],
    }


def format_knowledge(passages: Sequence[KnowledgePassage]) -> list[str]:
    if not passages:
        return []
    parts = ["## 知識庫檢索結果（公司規定與流程，設計通知對象、時限時參考）"]
    for index, passage in enumerate(passages):
        parts.append(
            f"### [{label_for(index)}] {passage.document_title}（段落 {passage.ordinal + 1}）\n"
            f"{clip(passage.content, MAX_PASSAGE_CHARS)}"
        )
    return parts


def build_user_prompt(
    inputs: AutomationInputs,
    passages: Sequence[KnowledgePassage],
    *,
    document_chars: int,
) -> str:
    parts = [f"## 應用\n代碼：{inputs.app_code}\n名稱：{inputs.app_name}"]
    if inputs.app_version is not None:
        parts[0] += f"\n測試環境版本：v{inputs.app_version}"
    if inputs.project_summary:
        parts.append("## 專案摘要\n" + inputs.project_summary.strip())
    if inputs.latest_request:
        parts.append(
            "## 使用者這次的需求說明（最新一則訊息）\n" + clip(inputs.latest_request, 2000)
        )
    if inputs.documents:
        parts.append("## 已確認的需求文件")
        parts += format_documents(inputs.documents, document_chars)
    if inputs.structured:
        structured = {
            key: inputs.structured.get(key)
            for key in ("summary", "roles", "processes", "modules")
            if inputs.structured.get(key)
        }
        parts.append(
            "## 已確認的結構化需求（processes、roles）\n" + _json(structured, document_chars)
        )
    parts.append(
        "## 應用定義（這次部署的 DSL，流程只能引用這裡的代碼）\n"
        + _json(dsl_outline(inputs.dsl), 24_000)
    )
    events = "\n".join(f"- `{code}`：{label}" for code, label in inputs.event_types)
    parts.append("## 可用的觸發事件型別\n" + events)
    parts += format_knowledge(passages)
    if inputs.existing_flows:
        existing = [
            {
                "key": f.key,
                "name": f.name,
                "status": f.status,
                "version": f.current_version,
                "spec": f.spec,
            }
            for f in inputs.existing_flows
        ]
        parts.append(
            "## Agent 先前產生的流程（修改：沿用 key；沒有要改的照原樣交回）\n"
            + _json(existing, 24_000)
        )
        task = "這次是修改：依需求說明調整流程，沿用既有流程的 key。"
    else:
        task = "這是第一次產生自動化流程。"
    parts.append(
        "## 這個階段要做的事\n"
        f"依需求設計自動化流程，呼叫 {SUBMIT_AUTOMATION_TOOL_NAME} 提交 flows；{task}"
        "沒有自動化需求就交空陣列。"
    )
    return "\n\n".join(parts)
