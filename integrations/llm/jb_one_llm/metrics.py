"""AI Gateway 的 Prometheus 指標（#45）。

Gateway 在 api 與 worker 兩種程序裡都會執行，指標定義在這裡，由各程序自己的 `/metrics` 匯出
（worker 是 prefork，多個子程序的值靠 `PROMETHEUS_MULTIPROC_DIR` 彙總，見
`jb_one_worker.observability`）。

- 所有指標都有 label：多程序模式下，沒有被觀測過的 label 組合不會建立檔案。
- 只記數字與低基數的分類（provider、model、agent_code、error_code），不記任何內容。
- 熔斷「目前是否開路」是跨程序的 Redis 狀態，由 api 在被抓取時讀 Redis 設定
  `jb_one_ai_circuit_open`（`app.api.metrics`）；這裡只記開路與拒絕的次數。
"""

from __future__ import annotations

from decimal import Decimal

from prometheus_client import Counter, Histogram

CALLS = Counter(
    "jb_one_ai_calls_total",
    "AI Gateway 實際送到 Provider 的呼叫次數（含重試後的最終結果）",
    ["provider", "model", "agent_code", "status"],
)
FAILURES = Counter(
    "jb_one_ai_call_failures_total",
    "AI Gateway 失敗次數（含呼叫前就被擋下的預算、熔斷、未設定），依錯誤代碼",
    ["provider", "error_code"],
)
TOKENS = Counter(
    "jb_one_ai_tokens_total",
    "AI Gateway 使用的 Token 數",
    ["provider", "model", "direction"],
)
COST = Counter(
    "jb_one_ai_cost_twd_total",
    "AI Gateway 呼叫成本（NT$，依價格表換算；沒有價格的模型不計）",
    ["provider", "model"],
)
LATENCY = Histogram(
    "jb_one_ai_call_duration_seconds",
    "AI Gateway 單次呼叫耗時（含重試與退避）",
    ["provider", "status"],
    buckets=(0.5, 1, 2, 5, 10, 20, 30, 60, 120, 300, 600),
)
CIRCUIT_OPENED = Counter(
    "jb_one_ai_circuit_opened_total",
    "熔斷器開路次數（連續失敗達門檻）",
    ["provider"],
)
CIRCUIT_REJECTIONS = Counter(
    "jb_one_ai_circuit_rejections_total",
    "熔斷開路期間被直接拒絕的呼叫次數",
    ["provider"],
)


def record_call(
    *,
    provider: str,
    model: str,
    agent_code: str | None,
    status: str,
    input_tokens: int,
    output_tokens: int,
    cost_twd: Decimal | None,
    latency_seconds: float,
    error_code: str | None,
) -> None:
    """Gateway 每寫一筆 `llm_calls` 就記一次（成功或失敗）。"""
    model = model or "unknown"
    CALLS.labels(provider, model, agent_code or "none", status).inc()
    LATENCY.labels(provider, status).observe(max(latency_seconds, 0.0))
    if input_tokens:
        TOKENS.labels(provider, model, "input").inc(input_tokens)
    if output_tokens:
        TOKENS.labels(provider, model, "output").inc(output_tokens)
    if cost_twd:
        COST.labels(provider, model).inc(float(cost_twd))
    if status != "succeeded":
        FAILURES.labels(provider, error_code or "UNKNOWN").inc()


def record_rejection(*, provider: str, error_code: str) -> None:
    """呼叫前就被擋下（預算、熔斷、未設定、max_tokens）：沒有送到 Provider，也不寫 `llm_calls`。"""
    FAILURES.labels(provider, error_code).inc()


def record_circuit_opened(provider: str) -> None:
    CIRCUIT_OPENED.labels(provider).inc()


def record_circuit_rejection(provider: str) -> None:
    CIRCUIT_REJECTIONS.labels(provider).inc()
