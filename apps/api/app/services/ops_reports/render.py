"""報告的 Markdown 模板：段落固定、數字全部來自 metrics；AI 摘要有才多一段（放在最前面）。"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

SEVERITY_LABELS = {"critical": "Critical", "high": "High", "medium": "Medium", "low": "Low"}
STATUS_LABELS = {
    "open": "待處理",
    "acknowledged": "已確認",
    "diagnosing": "診斷中",
    "auto_fixing": "自動修復中",
    "waiting_human": "待人工處置",
    "resolved": "已解決",
    "false_positive": "誤報",
}
AGENT_ACTION_LABELS = (
    ("succeeded", "成功（驗證通過）"),
    ("verification_failed", "執行後驗證未通過"),
    ("failed", "執行失敗"),
    ("refused", "拒絕（停用或達上限）"),
    ("precheck_failed", "前置檢查未通過"),
)
AI_HEADING = "摘要與建議"


def fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    total = round(seconds)
    if total < 60:
        return f"{total} 秒"
    days, rest = divmod(total, 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    parts = []
    if days:
        parts.append(f"{days} 天")
    if hours:
        parts.append(f"{hours} 小時")
    if minutes:
        parts.append(f"{minutes} 分")
    return " ".join(parts) or "0 分"


def fmt_bytes(value: int | None) -> str:
    if value is None:
        return "—"
    size = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(size) < 1024 or unit == "TB":
            return f"{int(size)} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{value} B"


def fmt_signed_bytes(value: int | None) -> str:
    if value is None:
        return "—（沒有上一期報告可比較）"
    return ("+" if value >= 0 else "-") + fmt_bytes(abs(value))


def fmt_pct(value: float | None) -> str:
    return "—" if value is None else f"{value:g}%"


def fmt_money(value: float) -> str:
    return f"NT${value:,.2f}"


def _local(value: str | datetime, tz: ZoneInfo) -> str:
    moment = datetime.fromisoformat(value) if isinstance(value, str) else value
    return moment.astimezone(tz).strftime("%Y-%m-%d %H:%M")


def _table(header: list[str], rows: list[list[str]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join("---" for _ in header) + " |"]
    lines += ["| " + " | ".join(r) + " |" for r in rows]
    return lines


def demote_headings(text: str) -> str:
    """AI 文字裡的標題一律降到第三層以下，避免破壞固定的段落結構。"""
    lines = []
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("#"):
            level = len(stripped) - len(stripped.lstrip("#"))
            line = "###" + "#" * max(0, level - 3) + " " + stripped.lstrip("#").strip()
        lines.append(line)
    return "\n".join(lines)


def render_markdown(
    *,
    title: str,
    metrics: dict[str, Any],
    tz: ZoneInfo,
    generated_at: datetime,
    generated_by: str,
    ai_summary: str | None,
) -> str:
    m = metrics
    period = m["period"]
    last_second = datetime.fromisoformat(period["end"]).astimezone(tz) - timedelta(seconds=1)
    av, inc, mttr = m["availability"], m["incidents"], m["mttr"]
    rem, fp, llm, cap, bk = (
        m["remediation"],
        m["false_positive"],
        m["llm"],
        m["capacity"],
        m["backups"],
    )
    source = "排程自動產生" if generated_by == "schedule" else "手動產生"
    attach = cap["attachments"]
    backup_result = "成功" if bk["last_status"] == "succeeded" else "失敗"
    last_backup = (
        f"{backup_result}（{_local(bk['last_finished_at'], tz)}）"
        if bk["last_finished_at"]
        else "期間內沒有備份紀錄"
    )
    out: list[str] = [
        f"# {title}",
        "",
        f"> 統計期間：{_local(period['start'], tz)} ～ {last_second.strftime('%Y-%m-%d %H:%M')}"
        f"（{tz.key}）",
        f"> 產生時間：{_local(generated_at, tz)}（{source}）",
        "",
    ]
    if ai_summary:
        out += [
            f"## {AI_HEADING}",
            "",
            "> 本段由 AI 依下列統計數字撰寫，僅供參考；數字以各段表格為準。",
            "",
            demote_headings(ai_summary.strip()),
            "",
        ]
    out += [
        "## 關鍵指標",
        "",
        *_table(
            ["指標", "數值"],
            [
                ["可用性（估算）", fmt_pct(av["percent"])],
                ["異常數", str(inc["total"])],
                ["MTTR（平均修復時間）", fmt_duration(mttr["mean_seconds"])],
                ["自動修復比例", fmt_pct(rem["auto_fix_percent"])],
                ["誤報率", fmt_pct(fp["percent"])],
                ["AI 成本", fmt_money(llm["cost_twd"])],
                ["備份成功率", fmt_pct(bk["success_percent"])],
            ],
        ),
        "",
        "## 可用性",
        "",
        f"- 可用性（估算）：**{fmt_pct(av['percent'])}**",
        f"- 停機時間：{fmt_duration(av['downtime_seconds'])}（{av['outage_count']} 次服務不健康）",
    ]
    if av["services"]:
        out += [
            "",
            *_table(
                ["服務", "停機時間", "次數"],
                [
                    [s["service"], fmt_duration(s["downtime_seconds"]), str(s["outages"])]
                    for s in av["services"]
                ],
            ),
        ]
    out += [
        "",
        "## 異常紀錄",
        "",
        f"- 期間內建立的異常：**{inc['total']}** 筆",
        "",
        *_table(
            ["嚴重度", "筆數"],
            [
                [label, str(inc["by_severity"].get(code, 0))]
                for code, label in SEVERITY_LABELS.items()
            ],
        ),
        "",
        f"- MTTR：{fmt_duration(mttr['mean_seconds'])}（{mttr['resolved_count']} 筆已解決；"
        f"最長 {fmt_duration(mttr['max_seconds'])}）",
    ]
    if inc["by_status"]:
        out += [
            "- 目前狀態："
            + "、".join(f"{STATUS_LABELS.get(k, k)} {v}" for k, v in inc["by_status"].items())
        ]
    actions = rem["agent_actions"]
    out += [
        "",
        "## 自動修復與誤報",
        "",
        f"- 自動修復比例：**{fmt_pct(rem['auto_fix_percent'])}**"
        f"（{rem['auto_fixed_incidents']} / {rem['incident_count']} 筆非誤報異常）",
        f"- 自動修復成功率：**{fmt_pct(rem['success_percent'])}**"
        f"（實際執行 {actions['executed']} 次）",
        f"- 誤報率：**{fmt_pct(fp['percent'])}**（{fp['count']} / {inc['total']} 筆標為誤報）",
        "",
        *_table(
            ["Agent 修復動作結果", "次數"],
            [[label, str(actions[code])] for code, label in AGENT_ACTION_LABELS],
        ),
        "",
        "## Token 與成本",
        "",
        f"- 模型呼叫：{llm['calls']:,} 次（失敗 {llm['failed_calls']:,} 次）",
        f"- Token：輸入 {llm['input_tokens']:,}、輸出 {llm['output_tokens']:,}",
        f"- 成本：**{fmt_money(llm['cost_twd'])}**"
        + (
            f"（另有 {llm['unpriced_calls']} 次呼叫缺價格，未計入）"
            if llm["unpriced_calls"]
            else ""
        ),
    ]
    if llm["by_agent"]:
        out += [
            "",
            *_table(
                ["Agent", "呼叫", "Token", "成本"],
                [
                    [
                        a["agent_code"],
                        f"{a['calls']:,}",
                        f"{a['tokens']:,}",
                        fmt_money(a["cost_twd"]),
                    ]
                    for a in llm["by_agent"]
                ],
            ),
        ]
    disk = cap["disk"]
    tasks = cap["daily_tasks"]
    out += [
        "",
        "## 容量趨勢",
        "",
        f"- 資料庫大小：{fmt_bytes(cap['database_size_bytes'])}"
        f"（較上一期 {fmt_signed_bytes(cap['database_size_change_bytes'])}）",
        f"- 附件：{attach['files']:,} 個、{fmt_bytes(attach['total_bytes'])}"
        f"（期間新增 {fmt_bytes(attach['added_bytes'])}）",
        "- 磁碟使用率："
        + (
            f"最高 {fmt_pct(disk['max_used_percent'])}"
            if disk["max_used_percent"] is not None
            else "暫時無法取得（Prometheus 查不到）"
        ),
        f"- 任務數：共 {tasks['total']:,} 個，平均每日 {tasks['average_per_day']:g} 個"
        + (
            f"，尖峰 {tasks['peak_date']}（{tasks['peak_count']} 個）" if tasks["peak_date"] else ""
        ),
    ]
    if 0 < len(tasks["by_day"]) <= 14:
        out += [
            "",
            *_table(["日期", "任務數"], [[d["date"], str(d["count"])] for d in tasks["by_day"]]),
        ]
    out += [
        "",
        *_table(
            ["月份", "呼叫", "成本"],
            [
                [c["month"], f"{c['calls']:,}", fmt_money(c["cost_twd"])]
                for c in cap["monthly_cost"]
            ],
        ),
        "",
        "## 備份狀態",
        "",
        f"- 期間內備份：{bk['total']} 次（成功 {bk['succeeded']}、失敗 {bk['failed']}），"
        f"成功率 {fmt_pct(bk['success_percent'])}",
        f"- 最近一次：{last_backup}",
        "- 最近一次成功："
        + (
            f"{_local(bk['last_success_at'], tz)}，{fmt_bytes(bk['last_success_size_bytes'])}"
            if bk["last_success_at"]
            else "期間內沒有成功的備份"
        ),
        "",
        "## 資料來源與說明",
        "",
        "- 可用性依 `service_unhealthy` 異常的持續時間估算（非探測結果），精度取決於告警偵測間隔。",
        "- 異常數、MTTR、誤報率以期間內建立的異常計算；自動修復只計 Agent 觸發的白名單動作。",
        "- 資料庫大小與磁碟使用率是產生報告當下的值；附件為累計到期間結束的總量。",
        "- 報告數字全部來自資料庫與監控查詢；AI 不參與計算，只可能撰寫「摘要與建議」。",
        "",
    ]
    return "\n".join(out)
