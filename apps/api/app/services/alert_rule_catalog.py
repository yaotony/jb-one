"""預設告警規則的唯一定義處（#48；母單 #43 User Story 9）。

規則集合固定在程式碼裡：IT Admin 只能調整閾值、嚴重度、開關與靜音時段（存在 `alert_rules`），
不能新增規則。`database/seeds/seed.py` 依這裡寫入預設值（已存在的規則只更新說明，保留 IT Admin
調過的設定）。

- `source="prometheus"`：Prometheus 評估的規則。worker 依 `alert_rules` 產生 rules 檔
  （`app/services/alert_rules.py` 的 `render_prometheus_rules`）並呼叫 reload；告警經 Alertmanager
  webhook 進平台。`expr` 用 `string.Template` 的 `${閾值名稱}` 代入閾值。
- `source="internal"`：平台內部事件，不經 Prometheus；worker 偵測到時直接呼叫
  `app.services.incidents.report_incident`（任務卡住、Agent 連續失敗、Gateway 熔斷、備份失敗；
  P7-h #60 的應用健康、程式碼服務健康、觀察期失敗）。

每條規則的 `target` 是指紋的一部分（指紋＝規則代碼＋目標）：同一條規則、同一個目標在未關閉前
合併成一筆異常。Prometheus 規則以 label 樣板（`{{ $labels.x }}`）在告警上帶出 `target`。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

RuleSource = Literal["prometheus", "internal"]

# 規則代碼（內部事件呼叫 report_incident 時使用）
SERVICE_UNHEALTHY = "service_unhealthy"
HTTP_5XX_RATIO = "api_5xx_ratio"
P95_LATENCY = "api_p95_latency"
TASK_STUCK = "task_stuck"
AGENT_CONSECUTIVE_FAILURES = "agent_consecutive_failures"
QUEUE_BACKLOG = "queue_backlog"
SLOW_QUERY = "slow_query"
DB_CONNECTIONS = "db_connections"
DISK_USAGE = "disk_usage"
BACKUP_FAILED = "backup_failed"
GATEWAY_CIRCUIT_OPEN = "gateway_circuit_open"
COST_ANOMALY = "cost_anomaly"
SECURITY_DB_REFRESH_FAILED = "security_db_refresh_failed"  # P5-c #74
# 應用層健康（P7-h #60）：正式環境的 runtime 應用健康、程式碼服務健康、觀察期失敗
APP_UNHEALTHY = "app_unhealthy"
CODE_SERVICE_UNHEALTHY = "code_service_unhealthy"
APP_OBSERVATION_FAILED = "app_observation_failed"


@dataclass(frozen=True)
class ThresholdSpec:
    key: str
    label: str
    unit: str
    default: float
    minimum: float
    maximum: float
    integer: bool = False


@dataclass(frozen=True)
class RuleDefinition:
    code: str
    name: str
    description: str
    severity: str
    source: RuleSource
    service: str | None = None
    thresholds: tuple[ThresholdSpec, ...] = field(default_factory=tuple)
    # 以下只有 prometheus 規則使用
    expr: str | None = None
    for_threshold: str | None = None
    target_label: str | None = None
    service_label: str | None = None
    summary: str | None = None

    def default_thresholds(self) -> dict[str, float]:
        return {spec.key: spec.default for spec in self.thresholds}

    def threshold_spec(self, key: str) -> ThresholdSpec | None:
        return next((spec for spec in self.thresholds if spec.key == key), None)


def _for(default: float, *, minimum: float = 0) -> ThresholdSpec:
    return ThresholdSpec("for_minutes", "持續時間", "分鐘", default, minimum, 1440, integer=True)


def _window(default: float = 5) -> ThresholdSpec:
    return ThresholdSpec("window_minutes", "計算區間", "分鐘", default, 1, 1440, integer=True)


_FS_FILTER = 'fstype!~"tmpfs|overlay|squashfs|ramfs"'

RULES: tuple[RuleDefinition, ...] = (
    RuleDefinition(
        code=SERVICE_UNHEALTHY,
        name="服務不健康",
        description=(
            "平台 API、worker、PostgreSQL、Redis 任一服務持續抓不到指標（健康狀態未知或已停止）"
        ),
        severity="critical",
        source="prometheus",
        thresholds=(_for(1, minimum=1),),
        expr='up{job=~"api|worker|postgres|redis"} == 0',
        for_threshold="for_minutes",
        target_label="{{ $labels.job }}/{{ $labels.instance }}",
        service_label="{{ $labels.job }}",
        summary=(
            "{{ $labels.job }}（{{ $labels.instance }}）超過 ${for_minutes} 分鐘無法取得健康狀態"
        ),
    ),
    RuleDefinition(
        code=HTTP_5XX_RATIO,
        name="API 5xx 比例過高",
        description="平台 API 回應 5xx 的比例超過門檻",
        severity="high",
        source="prometheus",
        service="api",
        thresholds=(
            ThresholdSpec("ratio_percent", "5xx 比例上限", "%", 2, 0.1, 100),
            _window(5),
            _for(5),
        ),
        expr=(
            'sum(rate(jb_one_http_requests_total{status=~"5.."}[${window_minutes}m]))'
            " / clamp_min(sum(rate(jb_one_http_requests_total[${window_minutes}m])), 1e-9)"
            " * 100 > ${ratio_percent}"
        ),
        for_threshold="for_minutes",
        target_label="api",
        service_label="api",
        summary="平台 API 最近 ${window_minutes} 分鐘 5xx 比例超過 ${ratio_percent}%",
    ),
    RuleDefinition(
        code=P95_LATENCY,
        name="API P95 延遲過高",
        description="平台 API 的 P95 回應時間超過門檻（規格書 3.2：P95 < 500 ms）",
        severity="medium",
        source="prometheus",
        service="api",
        thresholds=(
            ThresholdSpec("p95_ms", "P95 上限", "毫秒", 500, 50, 60000, integer=True),
            _window(5),
            _for(5),
        ),
        expr=(
            "histogram_quantile(0.95, sum by (le) (rate("
            'jb_one_http_request_duration_seconds_bucket{route!~"/metrics|.*/events.*"}'
            "[${window_minutes}m]))) * 1000 > ${p95_ms}"
        ),
        for_threshold="for_minutes",
        target_label="api",
        service_label="api",
        summary="平台 API P95 延遲超過 ${p95_ms} ms 持續 ${for_minutes} 分鐘",
    ),
    RuleDefinition(
        code=TASK_STUCK,
        name="Agent 任務卡住",
        description="Agent 任務在同一個階段執行超過該階段逾時設定的倍數（預設兩倍）",
        severity="high",
        source="internal",
        service="worker",
        thresholds=(ThresholdSpec("timeout_multiplier", "逾時倍數", "倍", 2, 1.2, 20),),
    ),
    RuleDefinition(
        code=AGENT_CONSECUTIVE_FAILURES,
        name="Agent 連續失敗",
        description="同一個 Agent 最近連續失敗達門檻次數（不分任務）",
        severity="high",
        source="internal",
        service="worker",
        thresholds=(ThresholdSpec("count", "連續失敗次數", "次", 3, 2, 50, integer=True),),
    ),
    RuleDefinition(
        code=QUEUE_BACKLOG,
        name="佇列積壓",
        description="Celery 佇列等待中的訊息數持續超過上限",
        severity="medium",
        source="prometheus",
        service="worker",
        thresholds=(
            ThresholdSpec("max_length", "佇列長度上限", "則", 20, 1, 1_000_000, integer=True),
            _for(10),
        ),
        expr="max by (queue) (jb_one_celery_queue_length) > ${max_length}",
        for_threshold="for_minutes",
        target_label="{{ $labels.queue }}",
        service_label="worker",
        summary="Celery 佇列 {{ $labels.queue }} 積壓超過 ${max_length} 則",
    ),
    RuleDefinition(
        code=SLOW_QUERY,
        name="資料庫慢查詢",
        description="PostgreSQL 有執行中的交易超過時間上限",
        severity="medium",
        source="prometheus",
        service="postgres",
        thresholds=(
            ThresholdSpec("max_seconds", "交易時間上限", "秒", 30, 1, 86400, integer=True),
            _for(5),
        ),
        expr=(
            'max by (datname) (pg_stat_activity_max_tx_duration{state="active"}) > ${max_seconds}'
        ),
        for_threshold="for_minutes",
        target_label="{{ $labels.datname }}",
        service_label="postgres",
        summary="資料庫 {{ $labels.datname }} 有交易執行超過 ${max_seconds} 秒",
    ),
    RuleDefinition(
        code=DB_CONNECTIONS,
        name="資料庫連線數接近上限",
        description="PostgreSQL 連線數佔 max_connections 的比例超過門檻",
        severity="high",
        source="prometheus",
        service="postgres",
        thresholds=(
            ThresholdSpec("usage_percent", "連線使用率上限", "%", 80, 10, 100),
            _for(5),
        ),
        expr=(
            "sum(pg_stat_activity_count) / clamp_min(max(pg_settings_max_connections), 1)"
            " * 100 > ${usage_percent}"
        ),
        for_threshold="for_minutes",
        target_label="postgres",
        service_label="postgres",
        summary="PostgreSQL 連線數超過上限的 ${usage_percent}%",
    ),
    RuleDefinition(
        code=DISK_USAGE,
        name="磁碟使用率過高",
        description="主機檔案系統使用率超過門檻",
        severity="high",
        source="prometheus",
        service="host",
        thresholds=(
            ThresholdSpec("usage_percent", "磁碟使用率上限", "%", 85, 10, 100),
            _for(5),
        ),
        expr=(
            f"(1 - node_filesystem_avail_bytes{{{_FS_FILTER}}}"
            f" / node_filesystem_size_bytes{{{_FS_FILTER}}}) * 100 > ${{usage_percent}}"
        ),
        for_threshold="for_minutes",
        target_label="{{ $labels.instance }}:{{ $labels.mountpoint }}",
        service_label="host",
        summary="{{ $labels.mountpoint }} 磁碟使用率超過 ${usage_percent}%",
    ),
    RuleDefinition(
        code=BACKUP_FAILED,
        name="備份失敗",
        description="資料庫備份失敗或中斷（ops-worker 回報）",
        severity="high",
        source="internal",
        service="ops-worker",
    ),
    RuleDefinition(
        code=GATEWAY_CIRCUIT_OPEN,
        name="AI Gateway 熔斷",
        description="AI Gateway 對某個模型供應商連續失敗而熔斷（暫停呼叫）",
        severity="high",
        source="internal",
        service="ai-gateway",
    ),
    RuleDefinition(
        code=COST_ANOMALY,
        name="AI 成本異常",
        description="最近一小時的模型成本超過最近一天每小時平均的倍數（且超過最低金額）",
        severity="medium",
        source="prometheus",
        service="ai-gateway",
        thresholds=(
            ThresholdSpec("multiplier", "倍數", "倍", 3, 1.5, 100),
            ThresholdSpec("min_cost_twd", "最低金額", "NT$", 10, 0, 1_000_000),
            _for(0),
        ),
        expr=(
            "sum(increase(jb_one_ai_cost_twd_total[1h]))"
            " > ${multiplier} * (sum(increase(jb_one_ai_cost_twd_total[1d])) / 24)"
            " and sum(increase(jb_one_ai_cost_twd_total[1h])) > ${min_cost_twd}"
        ),
        for_threshold="for_minutes",
        target_label="ai-gateway",
        service_label="ai-gateway",
        summary="最近一小時 AI 成本超過日均每小時的 ${multiplier} 倍",
    ),
    RuleDefinition(
        code=SECURITY_DB_REFRESH_FAILED,
        name="弱點資料庫更新失敗",
        description=(
            "ops-worker 下載 Trivy 弱點資料庫失敗（P5-c #74）；超過 SECURITY_DB_MAX_AGE_HOURS "
            "沒有更新時，程式碼服務的建置會被資安掃描閘門擋下"
        ),
        severity="medium",
        source="internal",
        service="ops-worker",
    ),
    RuleDefinition(
        code=APP_UNHEALTHY,
        name="應用健康檢查失敗",
        description=(
            "已發布應用的正式環境健康檢查（Metadata Runtime 回報的 schema、DSL 版本與資料庫查詢）"
            "連續失敗達門檻次數（P7-h #60；觀察期內的失敗由觀察期處理）"
        ),
        severity="high",
        source="internal",
        service="runtime",
        thresholds=(ThresholdSpec("count", "連續失敗次數", "次", 3, 1, 50, integer=True),),
    ),
    RuleDefinition(
        code=CODE_SERVICE_UNHEALTHY,
        name="程式碼服務不健康",
        description=(
            "已發布應用的正式環境程式碼服務 health_path 連續失敗達門檻次數；目標是"
            "「production/應用代碼/服務」，白名單動作 restart_code_service 可以重啟它（P7-h #60）"
        ),
        severity="high",
        source="internal",
        service="code-service",
        thresholds=(ThresholdSpec("count", "連續失敗次數", "次", 3, 1, 50, integer=True),),
    ),
    RuleDefinition(
        code=APP_OBSERVATION_FAILED,
        name="發布觀察期失敗",
        description=(
            "正式發布後的觀察期內健康檢查連續失敗，但沒有自動回復（版本 rollback_safe=false、"
            "沒有上一版、或回復本身失敗），需要人判斷（P7-h #60，ADR-0008）"
        ),
        severity="critical",
        source="internal",
        service="runtime",
    ),
)

RULES_BY_CODE: dict[str, RuleDefinition] = {rule.code: rule for rule in RULES}


def _validate() -> None:
    severities = {"critical", "high", "medium", "low"}
    for rule in RULES:
        if rule.severity not in severities:
            raise RuntimeError(f"規則 {rule.code} 的嚴重度不合法：{rule.severity}")
        if rule.source == "prometheus" and not (rule.expr and rule.target_label and rule.summary):
            raise RuntimeError(f"Prometheus 規則 {rule.code} 缺少 expr／target_label／summary")
        keys = [spec.key for spec in rule.thresholds]
        if len(keys) != len(set(keys)):
            raise RuntimeError(f"規則 {rule.code} 的閾值名稱重複")
        for spec in rule.thresholds:
            if not spec.minimum <= spec.default <= spec.maximum:
                raise RuntimeError(f"規則 {rule.code} 的 {spec.key} 預設值超出範圍")


_validate()
