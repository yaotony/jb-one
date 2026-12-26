#!/usr/bin/env python3
"""把 k6 摘要 JSON 與 docker stats 取樣整理成 Markdown 報告，並與規格目標比對（#50）。

用法：report.py --summary summary.json [--stats docker-stats.jsonl] [--out report.md]
結束碼：0 全部達標，1 有項目不達標（含規模未達 100 人），2 輸入檔有問題。
只用標準函式庫，測試在 apps/api/tests/test_loadtest_report.py。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

# 規格書 3.2 非功能需求
TARGET_USERS = 100
TARGET_API_P95_MS = 500
TARGET_PAGE_P95_MS = 3000
TARGET_AI_TASKS = 10
MAX_ERROR_RATE = 0.01

# 情境名稱（給人看）；順序即報告順序
API_OPS = {
    "login": "登入",
    "auth_me": "取得登入者（Dashboard 頁）",
    "dashboard_summary": "Dashboard 摘要",
    "users_list": "使用者列表",
    "conversation_create": "建立對話",
    "message_send": "送出訊息",
    "ai_generate": "建立 AI 任務（受理）",
    "sse_ticket": "取得 SSE ticket",
    "task_get": "查詢任務狀態",
}
PAGES = {
    "dashboard": "Dashboard 頁（HTML＋API 並行）",
    "users": "使用者管理頁（HTML＋API 並行）",
    "web_login": "Web 登入頁 HTML",
    "web_dashboard": "Web Dashboard HTML",
    "web_projects": "Web 專案頁 HTML",
}

PASS = "通過"
FAIL = "不通過"
NA = "未測"


def values(metrics: dict[str, Any], name: str) -> dict[str, float] | None:
    metric = metrics.get(name)
    if metric is None:
        return None
    found = metric.get("values", metric)
    return found if isinstance(found, dict) else None


def _num(vals: dict[str, float] | None, key: str) -> float | None:
    if vals is None:
        return None
    value = vals.get(key)
    return float(value) if isinstance(value, int | float) else None


def fmt_ms(value: float | None) -> str:
    if value is None:
        return "—"
    if value >= 1000:
        return f"{value / 1000:.2f} s"
    return f"{value:.0f} ms"


def fmt_pct(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:.2f}%"


def verdict(ok: bool | None) -> str:
    return NA if ok is None else (PASS if ok else FAIL)


def parse_percent(text: str) -> float:
    return float(text.strip().rstrip("%") or 0)


_UNITS = {"b": 1, "kib": 1024, "mib": 1024**2, "gib": 1024**3, "kb": 1000, "mb": 1000**2, "gb": 1000**3}


def parse_bytes(text: str) -> float:
    """`123.4MiB`、`1.2GiB`、`512kB` → 位元組。"""
    match = re.fullmatch(r"\s*([\d.]+)\s*([A-Za-z]+)\s*", text)
    if not match:
        return 0.0
    return float(match.group(1)) * _UNITS.get(match.group(2).lower(), 1)


def service_of(container: str, project: str | None) -> str:
    name = container
    if project and name.startswith(project + "-"):
        name = name[len(project) + 1 :]
    return re.sub(r"-\d+$", "", name)


def aggregate_stats(lines: list[str]) -> dict[str, dict[str, float]]:
    """每個 service 的 CPU（平均、最大，單位：% of 1 core）與記憶體（平均、最大，MiB）。"""
    cpu: dict[str, list[float]] = defaultdict(list)
    mem: dict[str, list[float]] = defaultdict(list)
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        service = service_of(str(row.get("Name", "")), row.get("Project"))
        if not service:
            continue
        cpu[service].append(parse_percent(str(row.get("CPUPerc", "0"))))
        mem[service].append(parse_bytes(str(row.get("MemUsage", "0B / 0B")).split("/")[0]) / 1024**2)
    return {
        service: {
            "samples": float(len(cpu[service])),
            "cpu_avg": sum(cpu[service]) / len(cpu[service]),
            "cpu_max": max(cpu[service]),
            "mem_avg": sum(mem[service]) / len(mem[service]),
            "mem_max": max(mem[service]),
        }
        for service in sorted(cpu)
    }


def build_report(
    summary: dict[str, Any], stats_lines: list[str] | None = None, host_load: str | None = None
) -> tuple[str, bool]:
    """回傳 (Markdown, 是否全部達標)。"""
    meta = summary.get("meta", {})
    metrics = summary.get("metrics", {})
    api_target = float(meta.get("apiP95Ms", TARGET_API_P95_MS))
    page_target = float(meta.get("pageP95Ms", TARGET_PAGE_P95_MS))
    vus = int(meta.get("vus", 0))
    ai_tasks = int(meta.get("aiTasks", 0))

    api_rows: list[tuple[str, str, dict[str, float | None], bool | None]] = []
    worst_api: tuple[str, float] | None = None
    error_total = 0.0
    request_total = 0.0
    for op, label in API_OPS.items():
        dur = values(metrics, f"http_req_duration{{op:{op}}}")
        count = _num(values(metrics, f"http_reqs{{op:{op}}}"), "count")
        failed = _num(values(metrics, f"http_req_failed{{op:{op}}}"), "rate")
        if dur is None or not count:
            continue
        stat = {
            "count": count,
            "err": failed,
            "p50": _num(dur, "p(50)") if "p(50)" in dur else _num(dur, "med"),
            "p95": _num(dur, "p(95)"),
            "p99": _num(dur, "p(99)"),
        }
        ok = None if stat["p95"] is None else stat["p95"] < api_target
        api_rows.append((op, label, stat, ok))
        if stat["p95"] is not None and (worst_api is None or stat["p95"] > worst_api[1]):
            worst_api = (label, stat["p95"])
        error_total += (failed or 0) * count
        request_total += count

    page_rows: list[tuple[str, str, dict[str, float | None], bool | None]] = []
    worst_page: tuple[str, float] | None = None
    for page, label in PAGES.items():
        dur = values(metrics, f"page_load{{page:{page}}}")
        if dur is None:
            continue
        stat = {
            "count": _num(dur, "count") or _num(values(metrics, "page_load"), "count"),
            "err": None,
            "p50": _num(dur, "p(50)") if "p(50)" in dur else _num(dur, "med"),
            "p95": _num(dur, "p(95)"),
            "p99": _num(dur, "p(99)"),
        }
        ok = None if stat["p95"] is None else stat["p95"] < page_target
        page_rows.append((page, label, stat, ok))
        if stat["p95"] is not None and (worst_page is None or stat["p95"] > worst_page[1]):
            worst_page = (label, stat["p95"])

    ai_ok = _num(values(metrics, "ai_task_ok"), "rate")
    ai_count = _num(values(metrics, "ai_task_ok"), "passes")
    ai_total = (ai_count or 0) + (_num(values(metrics, "ai_task_ok"), "fails") or 0)
    ai_dur = values(metrics, "ai_task_complete")
    sse_ok = _num(values(metrics, "sse_hold_ok"), "rate")
    sse_passes = _num(values(metrics, "sse_hold_ok"), "passes") or 0
    sse_total = sse_passes + (_num(values(metrics, "sse_hold_ok"), "fails") or 0)
    sse_hold = values(metrics, "sse_hold_seconds")
    overall_error = error_total / request_total if request_total else None

    criteria: list[tuple[str, str, str, bool | None]] = [
        (
            "同時使用者",
            f"≥ {TARGET_USERS}",
            f"{vus}（另有 {ai_tasks} 個 AI 任務 VU）",
            vus >= TARGET_USERS,
        ),
        (
            "API P95",
            f"< {api_target:.0f} ms（每個 API 操作）",
            "—" if worst_api is None else f"最慢：{worst_api[0]} {fmt_ms(worst_api[1])}",
            None if worst_api is None else all(r[3] for r in api_rows if r[3] is not None),
        ),
        (
            "頁面 P95",
            f"< {page_target / 1000:.0f} s",
            "未測（沒有設定 LOADTEST_WEB_URL）"
            if worst_page is None
            else f"最慢：{worst_page[0]} {fmt_ms(worst_page[1])}",
            None if worst_page is None else all(r[3] for r in page_rows if r[3] is not None),
        ),
        (
            "同時 AI 任務（假 Provider）",
            f"≥ {TARGET_AI_TASKS} 個同時跑完",
            "—"
            if ai_ok is None
            else f"{int(ai_count or 0)}/{int(ai_total)} 成功（同時 {ai_tasks} 個）",
            None if ai_ok is None else (ai_ok == 1 and ai_tasks >= TARGET_AI_TASKS),
        ),
        (
            "SSE 連線保持",
            "100% 保持到指定秒數",
            "—" if sse_ok is None else f"{int(sse_passes)}/{int(sse_total)}",
            None if sse_ok is None else sse_ok == 1,
        ),
        (
            "錯誤率（API 請求）",
            f"< {MAX_ERROR_RATE * 100:.0f}%",
            fmt_pct(overall_error),
            None if overall_error is None else overall_error < MAX_ERROR_RATE,
        ),
    ]
    passed = all(ok is not False for *_, ok in criteria) and any(ok for *_, ok in criteria)
    # 任何「不通過」都使整體不通過；「未測」不算通過也不算失敗，但至少要有一項實測
    lines: list[str] = []
    add = lines.append
    add("# 壓力測試報告")
    add("")
    add(f"- 整體結果：**{PASS if passed else FAIL}**")
    add(f"- 測試編號：`{meta.get('runId', '—')}`")
    add(f"- API：`{meta.get('baseUrl', '—')}`；Web：`{meta.get('webUrl') or '（未測）'}`")
    add(
        f"- 規模：{vus} 個同時使用者（含爬升 {meta.get('rampUp', '—')}、持續 {meta.get('duration', '—')}）"
        f"，AI 任務 {ai_tasks} 個同時 × {meta.get('aiRounds', '—')} 輪，SSE 每次保持 {meta.get('sseHoldSeconds', '—')} 秒"
    )
    iterations = _num(values(metrics, "iterations"), "count")
    http_total = _num(values(metrics, "http_reqs"), "count")
    add(f"- 總 HTTP 請求：{int(http_total) if http_total else '—'}；總迭代：{int(iterations) if iterations else '—'}")
    if host_load:
        add(f"- 測試機負載（load average 1／5／15 分鐘）：{host_load}；測試機同時有別的工作在跑時延遲會被拉高")
    if vus < TARGET_USERS:
        add(
            f"- 注意：本次 {vus} 人未達規格的 {TARGET_USERS} 人，屬縮小規模的驗證，"
            "「同時使用者」一項依規格判為不通過，其餘延遲數字僅供參考，不能代表 100 人的表現"
        )
    add("")
    add("## 與規格目標比對")
    add("")
    add("| 項目 | 規格目標 | 實測 | 結果 |")
    add("|---|---|---|---|")
    for name, target, actual, ok in criteria:
        add(f"| {name} | {target} | {actual} | {verdict(ok)} |")
    add("")

    def table(title: str, rows: list[tuple[str, str, dict[str, float | None], bool | None]], goal: str) -> None:
        add(f"## {title}")
        add("")
        if not rows:
            add("（沒有資料）")
            add("")
            return
        add(f"| 情境／操作 | 請求數 | 錯誤率 | P50 | P95 | P99 | 目標 | 結果 |")
        add("|---|---:|---:|---:|---:|---:|---|---|")
        for _, label, stat, ok in rows:
            count = stat["count"]
            add(
                f"| {label} | {int(count) if count else '—'} | {fmt_pct(stat['err'])} | {fmt_ms(stat['p50'])} "
                f"| {fmt_ms(stat['p95'])} | {fmt_ms(stat['p99'])} | {goal} | {verdict(ok)} |"
            )
        add("")

    table("API 延遲（每個操作）", api_rows, f"P95 < {api_target:.0f} ms")
    table("頁面載入", page_rows, f"P95 < {page_target / 1000:.0f} s")

    add("## AI 任務與 SSE")
    add("")
    add("| 項目 | 數值 |")
    add("|---|---|")
    add(f"| AI 任務成功 | {int(ai_count or 0)}/{int(ai_total)}（{fmt_pct(ai_ok)}） |")
    if ai_dur is not None:
        p50 = _num(ai_dur, "p(50)") if "p(50)" in ai_dur else _num(ai_dur, "med")
        add(
            f"| AI 任務完成時間（送出到結束） | P50 {fmt_ms(p50)}／P95 {fmt_ms(_num(ai_dur, 'p(95)'))}"
            f"／P99 {fmt_ms(_num(ai_dur, 'p(99)'))}（含排隊） |"
        )
    add(f"| SSE 保持成功 | {int(sse_passes)}/{int(sse_total)}（{fmt_pct(sse_ok)}） |")
    if sse_hold is not None:
        add(f"| SSE 實際保持秒數 | 平均 {_num(sse_hold, 'avg') or 0:.1f} s／最短 {_num(sse_hold, 'min') or 0:.1f} s |")
    add("")

    add("## 容器資源（docker stats 取樣）")
    add("")
    stats = aggregate_stats(stats_lines or [])
    if not stats:
        add("（沒有取得容器資源資料：目標不是本機 compose，或 docker 不可用）")
    else:
        add("| 服務 | 取樣數 | CPU 平均 | CPU 最大 | 記憶體平均 | 記憶體最大 |")
        add("|---|---:|---:|---:|---:|---:|")
        for service, s in stats.items():
            add(
                f"| {service} | {int(s['samples'])} | {s['cpu_avg']:.1f}% | {s['cpu_max']:.1f}% "
                f"| {s['mem_avg']:.0f} MiB | {s['mem_max']:.0f} MiB |"
            )
        add("")
        add("CPU 為 docker stats 的百分比，100% 代表用滿一顆核心（可超過 100%）。")
    add("")
    return "\n".join(lines), passed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--summary", required=True, type=Path)
    parser.add_argument("--stats", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--host-load", help="測試機的 load average 文字（寫進報告，解讀延遲時參考）")
    args = parser.parse_args(argv)
    try:
        summary = json.loads(args.summary.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"讀不到 k6 摘要 {args.summary}：{exc}", file=sys.stderr)
        return 2
    stats_lines = (
        args.stats.read_text(encoding="utf-8").splitlines() if args.stats and args.stats.exists() else []
    )
    markdown, passed = build_report(summary, stats_lines, args.host_load)
    if args.out:
        args.out.write_text(markdown + "\n", encoding="utf-8")
    print(markdown)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
