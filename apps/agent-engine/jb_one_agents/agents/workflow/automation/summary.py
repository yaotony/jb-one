"""A08 自動化流程（P6-g2 #72）的對話訊息、產出卡與結果：由程式從規格與寫入結果產生，不靠模型。

修改時（同 key 的流程產新版本）在對話說明差異：觸發、節點的增減與調整、外部連線。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from jb_one_agents.agents.workflow.automation import catalog as c
from jb_one_agents.agents.workflow.automation.ports import (
    AutomationInputs,
    ExistingAgentFlow,
    SavedFlow,
)

SUMMARY_LIMIT = 500
_CHANGE_LABELS = {"created": "新增", "updated": "新版本", "unchanged": "未變更"}
CONFIRM_HINT = (
    "請在右欄「自動化流程草稿」逐條確認啟用；確認時會選擇外部連線，"
    "沒有可用的連線請 IT Admin 在「自動化中心 › API 整合」建立並允許這個專案。"
)


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def trigger_text(spec: Mapping[str, Any], inputs: AutomationInputs) -> str:
    trigger = spec.get("trigger") or {}
    event = str(trigger.get("event_type"))
    text = inputs.event_label(event)
    if trigger.get("entity"):
        text += f"（{trigger['entity']}）"
    if trigger.get("cron"):
        text += f"（排程 {trigger['cron']}）"
    if trigger.get("environment") == "test":
        text += "［測試環境］"
    return text


def manual_items(spec: Mapping[str, Any]) -> list[dict[str, Any]]:
    """需人工提供：每條外部連線一項，再加上模型列的 manual_inputs。"""
    items: list[dict[str, Any]] = [
        {
            "item": f"{c.CONNECTION_TYPE_LABELS.get(str(n.get('type')), str(n.get('type')))}"
            f"：{n.get('purpose')}",
            "reason": "確認啟用時選擇要用的連線",
        }
        for n in _dicts(spec.get("connections"))
    ]
    items += [
        {"item": str(m.get("item")), "reason": m.get("reason")}
        for m in _dicts(spec.get("manual_inputs"))
    ]
    return items


def _node_signature(node: Mapping[str, Any]) -> tuple[Any, ...]:
    return (
        node.get("type"),
        node.get("after"),
        node.get("branch"),
        repr(sorted((node.get("parameters") or {}).items())),
    )


def spec_changes(
    previous: Mapping[str, Any] | None, current: Mapping[str, Any], inputs: AutomationInputs
) -> list[str]:
    """兩版規格的差異（給人看的句子）；沒有上一版規格時回空清單。"""
    if not previous:
        return []
    changes: list[str] = []
    if previous.get("trigger") != current.get("trigger"):
        changes.append(
            f"觸發改成 {trigger_text(current, inputs)}（原本 {trigger_text(previous, inputs)}）"
        )
    before = {str(n.get("name")): n for n in _dicts(previous.get("nodes"))}
    after = {str(n.get("name")): n for n in _dicts(current.get("nodes"))}
    added = [name for name in after if name not in before]
    removed = [name for name in before if name not in after]
    changed = [
        name
        for name in after
        if name in before and _node_signature(after[name]) != _node_signature(before[name])
    ]
    if added:
        changes.append("新增節點" + "、".join(f"「{n}」" for n in added))
    if removed:
        changes.append("拿掉節點" + "、".join(f"「{n}」" for n in removed))
    if changed:
        changes.append("調整節點" + "、".join(f"「{n}」" for n in changed))
    old_conn = {str(n.get("key")) for n in _dicts(previous.get("connections"))}
    new_conn = [n for n in _dicts(current.get("connections")) if str(n.get("key")) not in old_conn]
    if new_conn:
        changes.append("新增外部連線" + "、".join(str(n.get("purpose")) for n in new_conn))
    if previous.get("description") != current.get("description") and not changes:
        changes.append("更新說明")
    return changes


def _chain(spec: Mapping[str, Any]) -> str:
    names = [str(n.get("name")) for n in _dicts(spec.get("nodes"))]
    text = " → ".join(names[:6])
    return text + (" → …" if len(names) > 6 else "")


def flow_line(
    saved: SavedFlow,
    spec: Mapping[str, Any],
    previous: ExistingAgentFlow | None,
    inputs: AutomationInputs,
) -> str:
    if saved.change == "created":
        line = (
            f"新增「{saved.name}」v{saved.version}：{trigger_text(spec, inputs)} → {_chain(spec)}"
        )
    elif saved.change == "updated":
        before = previous.current_version if previous is not None else saved.version - 1
        diff = spec_changes(previous.spec if previous else None, spec, inputs)
        line = f"更新「{saved.name}」v{before} → v{saved.version}：" + (
            "；".join(diff) or "調整內容"
        )
    else:
        line = f"「{saved.name}」沒有變更（仍是 v{saved.version}）"
    if saved.trigger_kept:
        line += "（流程啟用中，觸發條件的變更沒有套用；要改觸發請先停用再到流程頁修改）"
    if saved.status == "active" and saved.change == "updated":
        line += "（啟用中，新版本要按「啟用新版本」才會生效）"
    return line


def conversation_message(
    saved: Sequence[SavedFlow],
    specs: Mapping[str, Mapping[str, Any]],
    inputs: AutomationInputs,
) -> str:
    existing = {f.key: f for f in inputs.existing_flows}
    lines = [flow_line(s, specs[s.key], existing.get(s.key), inputs) for s in saved]
    kept = [f.name for f in inputs.existing_flows if f.key not in specs]
    head = (
        f"自動化流程草稿已更新（{len(saved)} 條，尚未啟用的變更不會執行）："
        if inputs.existing_flows
        else f"已產生 {len(saved)} 條自動化流程草稿（尚未啟用）："
    )
    parts = [head, *(f"- {line}" for line in lines)]
    if kept:
        parts.append("這次沒有交回的流程保留不動：" + "、".join(f"「{n}」" for n in kept))
    manual = [
        f"- 「{s.name}」：{item['item']}"
        for s in saved
        if s.change != "unchanged"
        for item in manual_items(specs[s.key])
    ]
    if manual:
        parts += ["需人工提供：", *manual]
    parts.append(CONFIRM_HINT)
    return "\n".join(parts)


def flow_refs(
    saved: Sequence[SavedFlow], specs: Mapping[str, Mapping[str, Any]], inputs: AutomationInputs
) -> list[dict[str, Any]]:
    """子任務 `result.flows`：右欄「自動化流程草稿」的資料（狀態以 API 的即時資料為準）。"""
    refs: list[dict[str, Any]] = []
    for s in saved:
        spec = specs[s.key]
        trigger = spec.get("trigger") or {}
        refs.append(
            {
                "id": str(s.id),
                "key": s.key,
                "name": s.name,
                "trigger_event_type": str(trigger.get("event_type")),
                "trigger_label": trigger_text(spec, inputs),
                "cron": trigger.get("cron"),
                "summary": str(spec.get("description") or ""),
                "manual_inputs": [
                    {"item": str(m.get("item")), "reason": m.get("reason")}
                    for m in _dicts(spec.get("manual_inputs"))
                ],
                "connections": [
                    {"key": n.get("key"), "type": n.get("type"), "purpose": n.get("purpose")}
                    for n in _dicts(spec.get("connections"))
                ],
                "version": s.version,
                "change": s.change,
                "status": s.status,
                "trigger_kept": s.trigger_kept,
            }
        )
    return refs


def build_artifact(
    saved: Sequence[SavedFlow],
    specs: Mapping[str, Mapping[str, Any]],
    definitions: Mapping[str, Mapping[str, Any]],
    inputs: AutomationInputs,
    summary: str,
) -> dict[str, Any]:
    """產出卡（kind `automation_flows`），格式同 `generation.artifacts.build_artifact`。"""
    items = []
    manual_total = 0
    for s in saved:
        spec = specs[s.key]
        manual = manual_items(spec)
        manual_total += len(manual)
        detail = (
            f"{_CHANGE_LABELS[s.change]} v{s.version}；觸發：{trigger_text(spec, inputs)}；"
            f"{len(definitions[s.key].get('nodes') or [])} 個節點"
        )
        if manual:
            detail += "；需人工提供：" + "、".join(m["item"] for m in manual)
        items.append({"label": s.name, "detail": detail})
    text = summary.strip()
    if len(text) > SUMMARY_LIMIT:
        text = text[: SUMMARY_LIMIT - 1] + "…"
    return {
        "kind": "automation_flows",
        "title": "自動化流程",
        "summary": text,
        "counts": {
            "flows": len(saved),
            "nodes": sum(len(definitions[s.key].get("nodes") or []) for s in saved),
            "manual_inputs": manual_total,
        },
        "items": items,
        "link": None,
    }
