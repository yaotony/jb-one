"""產出卡（#86）：由程式從片段產生，不靠模型。

`build_artifact()` 回傳 `{"kind", "title", "summary", "counts", "items", "link"}`（寫在子任務
`result.artifact`，並隨 SSE `artifact.created` 推給前端）。各 kind 的內容：

| kind | 階段 | counts | items |
|---|---|---|---|
| `app_skeleton` | app_skeleton | modules、menu_items、roles、pages | 每個模組、每個角色 |
| `data_model` | data_model | entities、fields、permissions | 每個實體 |
| `pages` | ui | list、form、detail、dashboard、report、dashboards、reports | 每個頁面、每份報表 |
| `approvals` | workflow | approvals、states、transitions | 每個實體的流程 |
| `app_version` | app_release | version | 四階段摘要各一行（link＝`/apps/<code>/test`） |
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

SUMMARY_LIMIT = 500

# 階段 → (kind, title)
ARTIFACT_KINDS: dict[str, tuple[str, str]] = {
    "app_skeleton": ("app_skeleton", "模組與選單"),
    "data_model": ("data_model", "資料模型"),
    "ui": ("pages", "頁面"),
    "workflow": ("approvals", "簽核流程"),
    "app_release": ("app_version", "應用版本"),
}

_SCOPE_LABELS = {
    "own": "本人",
    "department": "本部門",
    "department_tree": "部門含下層",
    "all": "全部",
}
_PAGE_LABELS = {
    "list": "列表",
    "form": "表單",
    "detail": "明細",
    "dashboard": "儀表板",
    "service": "服務頁",
    "report": "報表頁",
}


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _names(codes: Sequence[Any], names: Mapping[str, str]) -> str:
    return "、".join(names.get(str(c), str(c)) for c in codes) or "（無）"


def _menu_leaves(menu: Sequence[Mapping[str, Any]]) -> int:
    total = 0
    for item in menu:
        children = _dicts(item.get("children"))
        total += _menu_leaves(children) if children else 1
    return total


def _skeleton(fragment: Mapping[str, Any]) -> tuple[dict[str, int], list[dict[str, str]]]:
    skeleton = fragment.get("skeleton") or {}
    entities = _dicts(skeleton.get("entities"))
    pages = _dicts(skeleton.get("pages"))
    modules = _dicts(skeleton.get("modules"))
    roles = _dicts(fragment.get("roles"))
    entity_names = {str(e.get("code")): str(e.get("name")) for e in entities}
    page_names = {str(p.get("code")): str(p.get("title")) for p in pages}
    scopes = {str(s.get("role")): str(s.get("scope")) for s in _dicts(skeleton.get("row_scopes"))}
    items = [
        {
            "label": str(m.get("name")),
            "detail": f"實體：{_names(m.get('entities') or [], entity_names)}；"
            f"頁面：{_names(m.get('pages') or [], page_names)}",
        }
        for m in modules
    ]
    items += [
        {
            "label": f"角色：{r.get('name')}",
            "detail": "資料列範圍："
            + _SCOPE_LABELS.get(scopes.get(str(r.get("code")), ""), "未指定"),
        }
        for r in roles
    ]
    counts = {
        "modules": len(modules),
        "menu_items": _menu_leaves(_dicts(fragment.get("menu"))),
        "roles": len(roles),
        "pages": len(pages),
    }
    return counts, items


def _data_model(fragment: Mapping[str, Any]) -> tuple[dict[str, int], list[dict[str, str]]]:
    entities = _dicts(fragment.get("entities"))
    fields = [_dicts(e.get("fields")) for e in entities]
    items = [
        {
            "label": f"{e.get('name')}（{e.get('code')}）",
            "detail": f"{len(fs)} 個欄位、"
            f"{sum(1 for f in fs if f.get('type') == 'reference')} 個參照、"
            f"{len(_dicts(e.get('indexes')))} 個索引",
        }
        for e, fs in zip(entities, fields, strict=True)
    ]
    counts = {
        "entities": len(entities),
        "fields": sum(len(fs) for fs in fields),
        "permissions": len(_dicts(fragment.get("permissions"))),
    }
    return counts, items


def _pages(fragment: Mapping[str, Any]) -> tuple[dict[str, int], list[dict[str, str]]]:
    pages = _dicts(fragment.get("pages"))
    items = [
        {
            "label": str(p.get("title")),
            "detail": f"{_PAGE_LABELS.get(str(p.get('type')), p.get('type'))} · "
            + str(
                p.get("entity") or p.get("dashboard") or p.get("report") or p.get("service") or "-"
            ),
        }
        for p in pages
    ]
    reports = _dicts(fragment.get("reports"))
    items += [
        {
            "label": f"報表：{r.get('name')}（{r.get('code')}）",
            "detail": f"{r.get('entity')} · "
            + ("統計" if _dicts(r.get("measures")) else "明細")
            + (f" · {r['chart']['type']}" if isinstance(r.get("chart"), dict) else ""),
        }
        for r in reports
    ]
    counts = {
        kind: sum(1 for p in pages if p.get("type") == kind)
        for kind in ("list", "form", "detail", "dashboard", "report")
    }
    counts["dashboards"] = len(_dicts(fragment.get("dashboards")))
    counts["reports"] = len(reports)
    return counts, items


def _approvals(
    fragment: Mapping[str, Any], entity_names: Mapping[str, str]
) -> tuple[dict[str, int], list[dict[str, str]]]:
    approvals = _dicts(fragment.get("approvals"))
    items: list[dict[str, str]] = []
    for approval in approvals:
        states = _dicts(approval.get("states"))
        transitions = _dicts(approval.get("transitions"))
        steps = sum(len(_dicts(t.get("steps"))) for t in transitions)
        code = str(approval.get("entity"))
        name = entity_names.get(code)
        items.append(
            {
                "label": f"{name}（{code}）" if name else code,
                "detail": "狀態："
                + " → ".join(str(s.get("name") or s.get("code")) for s in states)
                + f"；{len(transitions)} 個動作、{steps} 關簽核",
            }
        )
    counts = {
        "approvals": len(approvals),
        "states": sum(len(_dicts(a.get("states"))) for a in approvals),
        "transitions": sum(len(_dicts(a.get("transitions"))) for a in approvals),
    }
    return counts, items


def build_artifact(
    stage: str,
    fragment: Mapping[str, Any],
    summary: str,
    *,
    entity_names: Mapping[str, str] | None = None,
    version: int | None = None,
    stage_summaries: Sequence[tuple[str, str]] = (),
    link: str | None = None,
) -> dict[str, Any]:
    """產出卡。`entity_names`（實體代碼 → 名稱）給簽核流程的標籤用；`app_release` 另帶
    `version`、`stage_summaries`（[(階段名稱, 摘要)]）與 `link`。"""
    kind, title = ARTIFACT_KINDS[stage]
    if stage == "app_skeleton":
        counts, items = _skeleton(fragment)
    elif stage == "data_model":
        counts, items = _data_model(fragment)
    elif stage == "ui":
        counts, items = _pages(fragment)
    elif stage == "workflow":
        counts, items = _approvals(fragment, entity_names or {})
    else:
        counts = {"version": version or 0}
        items = [{"label": name, "detail": text} for name, text in stage_summaries]
    text = summary.strip()
    if len(text) > SUMMARY_LIMIT:
        text = text[: SUMMARY_LIMIT - 1] + "…"
    return {
        "kind": kind,
        "title": title,
        "summary": text,
        "counts": counts,
        "items": items,
        "link": link,
    }
