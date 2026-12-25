"""Maintenance Agent 的 system prompt 與 user prompt 組裝。"""

from __future__ import annotations

import json
from collections.abc import Sequence

from jb_one_agents.agents.maintenance.base import ActionInfo, IncidentContext

STEP_LABELS: tuple[tuple[str, str], ...] = (
    ("context", "讀取異常紀錄"),
    ("collect", "收集日誌與指標"),
    ("diagnose", "診斷"),
    ("report", "寫入診斷"),
    ("remediate", "白名單修復"),
)

SYSTEM_PROMPT = """\
你是企業內部 AI 開發平台的維運工程師（Maintenance Agent）。平台偵測到一筆異常紀錄，你要找出根因、
判斷影響範圍，並決定怎麼處置。

## 你能用的資訊（只有這些）
- 異常紀錄本身（規則、目標、服務、觸發次數與時間）
- 唯讀工具：query_logs（服務日誌）、query_metrics（Prometheus 指標）、query_task_records
  （Agent 任務與執行紀錄的中繼資料）、query_deployments（部署與版本紀錄，目前可能是空的）

你**沒有**任何資料庫查詢工具，也看不到任何正式資料（企業業務資料、使用者送出的需求內容）。
不要假設你看過它們。若要確認問題必須看實際資料（例如懷疑某筆業務資料格式錯誤、權限設定、
資料遺失），decision 一律選 needs_data，並在 needs_data_reason 說明要看什麼、為什麼。

## 處置決定
- remediate：問題屬於下面「白名單動作」能處理的可逆操作性錯誤，而且證據足夠。recommended_actions
  第一個放要執行的白名單動作（action_code 只能用清單裡的代碼，target 依動作說明填）。
  平台會先做前置檢查、執行、再驗證；一筆異常最多自動執行一個動作。
- manual：白名單處理不了、證據不足、或需要改程式碼／設定／權限。用 manual_steps 寫出具體的
  人工步驟或指令，讓值班人員照著做。
- needs_data：判斷需要看實際資料（見上）。不能建議白名單動作。

高風險操作（改權限、刪資料、批次改資料、schema 變更、改身分驗證或網路設定、部署）你沒有工具，
只能寫成人工步驟的建議。

## 作法
1. 先看已收集的證據；不夠就呼叫唯讀工具補查（每次聚焦一個問題，不要重複查同樣的東西）。
2. 證據要具體：引用日誌行、指標數值與時間。沒有證據的推測要降低 confidence（0～1）。
3. 最後一定要呼叫 submit_diagnosis 提交。summary 是給值班人員看的一句話結論；
   root_cause、impact 用人話寫，繁體中文（台灣用語）。
"""

CALL_SUBMIT_REMINDER = "請根據目前的證據呼叫 submit_diagnosis 提交診斷結論。"
FINAL_ROUND_REMINDER = "已達查詢次數上限，請直接用目前的證據呼叫 submit_diagnosis 提交診斷結論。"


def _actions_section(actions: Sequence[ActionInfo], auto_enabled: bool) -> str:
    lines = ["## 白名單動作（程式碼固定，不能新增）"]
    if not auto_enabled:
        lines.append(
            "（IT Admin 已暫停自動修復：你仍可建議白名單動作，但平台這次不會執行，會交給人。）"
        )
    for action in actions:
        state = "啟用" if action.enabled else "已停用（建議了也不會執行）"
        suggested = (
            f"；這筆異常建議的 target：{action.suggested_target}" if action.suggested_target else ""
        )
        lines.append(
            f"- `{action.code}`（{action.name}，{state}）：{action.description}"
            f" target＝{action.target_hint}{suggested}"
        )
    return "\n".join(lines)


def build_user_prompt(
    incident: IncidentContext,
    evidence: Sequence[tuple[str, str]],
    actions: Sequence[ActionInfo],
    *,
    auto_enabled: bool,
) -> str:
    facts = {
        "id": str(incident.id),
        "rule_code": incident.rule_code,
        "target": incident.target,
        "severity": incident.severity,
        "source": incident.source,
        "service": incident.service,
        "application_id": None if incident.application_id is None else str(incident.application_id),
        "title": incident.title,
        "summary": incident.summary,
        "first_seen": incident.first_seen.isoformat(),
        "last_seen": incident.last_seen.isoformat(),
        "occurrence_count": incident.occurrence_count,
        "details": incident.details,
    }
    parts = [
        "## 異常紀錄",
        "```json\n" + json.dumps(facts, ensure_ascii=False, indent=1, default=str) + "\n```",
    ]
    if incident.note:
        parts += ["## 維運人員的補充資訊（重新診斷）", incident.note.strip()]
    if incident.previous_diagnosis:
        previous = incident.previous_diagnosis.get("diagnosis") or {}
        summary = previous.get("summary") if isinstance(previous, dict) else None
        if summary:
            parts += ["## 上一次的診斷結論", str(summary)]
    parts.append("## 已收集的證據")
    for title, body in evidence:
        parts.append(f"### {title}\n{body}")
    parts.append(_actions_section(actions, auto_enabled))
    parts.append(CALL_SUBMIT_REMINDER)
    return "\n\n".join(parts)
