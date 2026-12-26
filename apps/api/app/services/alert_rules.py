"""告警規則：閾值驗證、靜音時段判斷、產生 Prometheus rules 檔（#48）。api 與 worker 共用。

- 規則本體在 `alert_rule_catalog.RULES`；`alert_rules` 表只存可調的參數。表裡沒有的閾值用預設值。
- 靜音時段存在 `alert_rules.silence_windows`（每筆有 `id`、`starts_at`、`ends_at`、`reason`）；
  `starts_at <= 現在 < ends_at` 時這條規則的異常照常記錄，但不通知。
- `render_prometheus_rules`：只輸出啟用中的 Prometheus 規則（內部事件規則不經 Prometheus）。
  輸出是 YAML（字串一律用 JSON 雙引號格式，兩者相容），worker 寫到 Prometheus 讀的目錄後呼叫
  `/-/reload`。內容只由規則代碼與數字組成，不含使用者輸入的文字。
"""

from __future__ import annotations

import json
import math
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from string import Template
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AlertRule
from app.services.alert_rule_catalog import RULES_BY_CODE, RuleDefinition

RULE_GROUP = "jb-one-alert-rules"
RULES_FILE_HEADER = (
    "# 由平台依 alert_rules 表產生（#48）。不要手動修改：IT Admin 調整規則後會被覆寫。\n"
    "# 調整閾值、開關請用 PATCH /api/v1/ops/alert-rules/{code}；說明見 docs/OPERATIONS.md。\n"
)
# 只保留結束不到這麼多天的靜音時段（更舊的在下次寫入時清掉）
SILENCE_HISTORY_DAYS = 30


class ThresholdError(ValueError):
    """閾值不合法；訊息可直接回給使用者。"""


def effective_thresholds(definition: RuleDefinition, stored: Mapping[str, Any]) -> dict[str, float]:
    """預設值疊上表裡存的值（只取規則定義裡有的鍵）。"""
    values = definition.default_thresholds()
    for key in values:
        raw = stored.get(key)
        if isinstance(raw, int | float) and not isinstance(raw, bool):
            values[key] = float(raw)
    return values


def validate_thresholds(
    definition: RuleDefinition, current: Mapping[str, Any], patch: Mapping[str, Any]
) -> dict[str, float]:
    """套用部分修改並驗證；回傳完整的閾值（含預設值）。"""
    if not definition.thresholds and patch:
        raise ThresholdError(f"規則 {definition.code} 沒有可調整的閾值")
    merged = effective_thresholds(definition, current)
    for key, raw in patch.items():
        spec = definition.threshold_spec(key)
        if spec is None:
            allowed = "、".join(s.key for s in definition.thresholds)
            raise ThresholdError(f"規則 {definition.code} 沒有閾值 {key}（可調整：{allowed}）")
        if isinstance(raw, bool) or not isinstance(raw, int | float) or not math.isfinite(raw):
            raise ThresholdError(f"{spec.label}（{key}）必須是數字")
        value = float(raw)
        if spec.integer and not value.is_integer():
            raise ThresholdError(f"{spec.label}（{key}）必須是整數")
        if not spec.minimum <= value <= spec.maximum:
            raise ThresholdError(
                f"{spec.label}（{key}）必須介於 {format_number(spec.minimum)}"
                f"～{format_number(spec.maximum)} {spec.unit}"
            )
        merged[key] = value
    return merged


def format_number(value: float) -> str:
    """PromQL 與畫面用的數字：整數不帶小數點，其餘最多 6 位有效小數。"""
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.6f}".rstrip("0").rstrip(".")


def stored_thresholds(values: Mapping[str, float]) -> dict[str, float | int]:
    """寫回 JSONB：整數存成 int（畫面與 API 好讀）。"""
    return {k: int(v) if float(v).is_integer() else v for k, v in values.items()}


# ---- 靜音時段 ----


@dataclass(frozen=True)
class Silence:
    id: uuid.UUID
    rule_code: str
    starts_at: datetime
    ends_at: datetime
    reason: str
    created_by: uuid.UUID | None
    created_at: datetime
    updated_at: datetime

    def active_at(self, moment: datetime) -> bool:
        return self.starts_at <= moment < self.ends_at

    def to_json(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "starts_at": self.starts_at.isoformat(),
            "ends_at": self.ends_at.isoformat(),
            "reason": self.reason,
            "created_by": None if self.created_by is None else str(self.created_by),
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        }


def parse_silences(rule: AlertRule) -> list[Silence]:
    """讀出規則的靜音時段；格式壞掉的項目略過（不讓一筆壞資料擋住告警處理）。"""
    silences: list[Silence] = []
    for item in rule.silence_windows or []:
        try:
            created_by = item.get("created_by")
            silences.append(
                Silence(
                    id=uuid.UUID(str(item["id"])),
                    rule_code=rule.code,
                    starts_at=datetime.fromisoformat(item["starts_at"]),
                    ends_at=datetime.fromisoformat(item["ends_at"]),
                    reason=str(item.get("reason") or ""),
                    created_by=uuid.UUID(created_by) if created_by else None,
                    created_at=datetime.fromisoformat(item["created_at"]),
                    updated_at=datetime.fromisoformat(item.get("updated_at") or item["created_at"]),
                )
            )
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return silences


def active_silence(rule: AlertRule | None, moment: datetime) -> Silence | None:
    if rule is None:
        return None
    return next((s for s in parse_silences(rule) if s.active_at(moment)), None)


async def load_rule(session: AsyncSession, code: str) -> AlertRule | None:
    rule: AlertRule | None = await session.scalar(select(AlertRule).where(AlertRule.code == code))
    return rule


async def load_rules(session: AsyncSession) -> list[AlertRule]:
    rows = await session.scalars(select(AlertRule).order_by(AlertRule.code))
    return list(rows)


# ---- Prometheus rules 檔 ----


def _q(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _substitute(template: str, values: Mapping[str, float]) -> str:
    return Template(template).safe_substitute({k: format_number(v) for k, v in values.items()})


def prometheus_rule(rule: AlertRule) -> dict[str, Any] | None:
    """一條啟用中的 Prometheus 規則（dict）；停用、內部事件或未知規則回 None。"""
    definition = RULES_BY_CODE.get(rule.code)
    if definition is None or definition.source != "prometheus" or not rule.enabled:
        return None
    assert definition.expr and definition.target_label and definition.summary  # noqa: S101
    values = effective_thresholds(definition, rule.thresholds or {})
    item: dict[str, Any] = {
        "alert": definition.code,
        "expr": _substitute(definition.expr, values),
    }
    if definition.for_threshold and values.get(definition.for_threshold, 0) > 0:
        item["for"] = f"{format_number(values[definition.for_threshold])}m"
    labels = {
        "rule_code": definition.code,
        "severity": rule.severity,
        "target": definition.target_label,
    }
    if definition.service_label:
        labels["service"] = definition.service_label
    item["labels"] = labels
    item["annotations"] = {
        "summary": _substitute(definition.summary, values),
        "description": definition.description,
    }
    return item


def render_prometheus_rules(rules: Iterable[AlertRule]) -> str:
    items = [
        item for rule in sorted(rules, key=lambda r: r.code) if (item := prometheus_rule(rule))
    ]
    lines = [RULES_FILE_HEADER.rstrip("\n"), "groups:"]
    if not items:
        lines[-1] = "groups: []"
        return "\n".join(lines) + "\n"
    lines += [f"  - name: {_q(RULE_GROUP)}", "    rules:"]
    for item in items:
        lines.append(f"      - alert: {_q(item['alert'])}")
        lines.append(f"        expr: {_q(item['expr'])}")
        if "for" in item:
            lines.append(f"        for: {_q(item['for'])}")
        for section in ("labels", "annotations"):
            lines.append(f"        {section}:")
            for key, value in item[section].items():
                lines.append(f"          {key}: {_q(value)}")
    return "\n".join(lines) + "\n"


def rule_sources(codes: Sequence[str]) -> dict[str, str]:
    return {code: RULES_BY_CODE[code].source for code in codes if code in RULES_BY_CODE}
