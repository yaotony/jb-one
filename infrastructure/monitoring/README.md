# infrastructure/monitoring

平台的指標與日誌底座（#45，Phase 7 P7-a）：Prometheus、Alertmanager、Grafana、Loki、promtail，
加上 postgres-exporter、redis-exporter、node-exporter。compose 服務定義在根目錄的
`docker-compose.yml`（profile `monitoring`），設定檔都在這個目錄。

```
prometheus/prometheus.yml      抓取目標（api、worker、exporter、監控元件本身）
prometheus/rules/platform.yml  固定規則：只有監控元件自己的健康檢查（平台規則由 ops-worker 產生，#48）
prometheus/generated-default/  alert_rules 全用預設值時產生的規則檔（參考與 promtool 驗證用，不會被載入）
alertmanager/alertmanager.yml  全部送平台告警 webhook（Bearer 共享密鑰，#48）
loki/loki.yml                  單機 Loki、檔案系統儲存、保留 LOKI_RETENTION_PERIOD
promtail/promtail.yml          讀 Docker json-file 日誌送 Loki，以 compose 服務名稱當 service 標籤
grafana/provisioning/          資料來源（Prometheus、Loki、Alertmanager）與儀表板 provider
grafana/dashboards/*.json      預置儀表板：平台總覽、AI 任務、資料庫與 Redis、容量
```

## 啟動

`.env.example` 預設 `COMPOSE_PROFILES=monitoring`，`make up` 就會連監控一起啟動：

```bash
cp .env.example .env      # 改 METRICS_TOKEN、GRAFANA_ADMIN_PASSWORD 等
make up                   # 平台＋監控
make monitoring-up        # 只啟動／更新監控元件（平台已在跑時）
make monitoring-down      # 只停監控元件；平台照常運作
make monitoring-check     # promtool／amtool／loki 驗證設定、儀表板 JSON 格式（需要 docker）
```

不想在本機跑監控：`.env` 設 `COMPOSE_PROFILES=`（空字串）。正式環境：

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d
```

prod 組合必填 `METRICS_TOKEN`、`GRAFANA_ADMIN_PASSWORD`（沒設定 `docker compose config` 就失敗），
所有監控 image 都是固定版本。

| 服務 | 開發主機位址 | prod |
|---|---|---|
| Grafana | `http://127.0.0.1:3001`（`GRAFANA_HOST_PORT`） | 只綁 `127.0.0.1:3001`，對外請經反向代理＋HTTPS |
| Prometheus | `http://127.0.0.1:9090`（`PROMETHEUS_HOST_PORT`） | 不對主機開 port |
| Alertmanager | `http://127.0.0.1:9093`（`ALERTMANAGER_HOST_PORT`） | 不對主機開 port |
| Loki、promtail、exporter | 不對主機開 port | 不對主機開 port |

## 帳號

- **Grafana**：只給 IT Admin 的獨立帳號，不接平台 SSO（第一版刻意不整合 Entra OIDC）。
  帳號 `GRAFANA_ADMIN_USER`（預設 `itadmin`）、密碼 `GRAFANA_ADMIN_PASSWORD`。
  開發 compose 沒設定密碼時用 `dev-only-grafana-password`，只限本機。
  不開放註冊、不允許匿名、不建其他組織。
- **密碼只在 Grafana 第一次啟動（建立 volume `grafana-data` 的資料庫）時套用**。之後改環境變數不會生效，請用：
  ```bash
  docker compose exec grafana grafana cli admin reset-admin-password '<新密碼>'
  ```
- Prometheus、Alertmanager 沒有登入機制：不對外開 port，開發時只綁 `127.0.0.1`。

## 指標從哪裡來

| 來源 | 端點 | 內容 |
|---|---|---|
| api | `GET http://api:8000/metrics` | `jb_one_http_requests_total`、`jb_one_http_request_duration_seconds`（路徑樣板、方法、狀態碼）；api 程序內的 AI Gateway 指標；`jb_one_celery_queue_length`、`jb_one_ai_circuit_open`（抓取時讀 Redis） |
| worker | `GET http://worker:9808/metrics` | `jb_one_celery_tasks_total`、`jb_one_celery_task_duration_seconds`、`jb_one_celery_task_wait_seconds`、`jb_one_celery_tasks_active`；worker 程序內的 AI Gateway 指標 |
| AI Gateway（兩邊都有） | — | `jb_one_ai_calls_total`、`jb_one_ai_call_failures_total`、`jb_one_ai_tokens_total`、`jb_one_ai_cost_twd_total`、`jb_one_ai_call_duration_seconds`、`jb_one_ai_circuit_opened_total`、`jb_one_ai_circuit_rejections_total` |
| postgres-exporter | `:9187` | 連線數、`pg_stat_activity_max_tx_duration`（最長交易＝慢查詢指標）、交易量、資料庫大小 |
| redis-exporter | `:9121` | 記憶體、連線、指令、Key |
| node-exporter | `:9100` | 主機磁碟、記憶體、CPU、網路 |

- **worker 怎麼匯出**：worker 是 Celery prefork（多個子程序）。子程序把指標寫到
  `PROMETHEUS_MULTIPROC_DIR`（tmpfs 底下的 `/tmp/prometheus-multiproc`），主程序在
  `WORKER_METRICS_PORT`（預設 9808，`0`＝關閉）開 HTTP server 彙總輸出；Prometheus 用 DNS 服務發現抓
  `worker:9808`，`--scale worker=N` 時每個副本都會被抓到。佇列長度與熔斷狀態是跨程序的 Redis 狀態，
  由 api 在被抓取時讀取（worker 全掛時佇列長度仍看得到）。
- **權限**：api 的 `/metrics` 與 worker 的指標 server 都要「來源 IP 在 `METRICS_ALLOWED_CIDRS` 內」
  且「`Authorization: Bearer <METRICS_TOKEN>`」，否則 403；`METRICS_TOKEN` 沒設定時一律 403。
  Prometheus 透過 compose config `metrics_token`（內容＝`METRICS_TOKEN`）讀同一個 token。
  `/metrics` 不在 OpenAPI 文件裡。詳見 `docs/SECURITY.md`。
- PostgreSQL 沒有啟用 `pg_stat_statements`（要改 `shared_preload_libraries`），所以沒有「每條 SQL 的耗時」；
  儀表板以「最長執行中交易」代表慢查詢。

## 日誌

- api、worker 的日誌都是一行一個 JSON（stdout），欄位：`timestamp`、`level`、`logger`、`event`，以及
  - `request_id`：api 每個請求都有（回應 header `X-Request-ID`）；api 發佈 Celery 任務時寫進訊息 header，
    worker 取出後綁定，所以同一個 Request ID 可以追到 worker 的日誌
  - `task_id`（Agent 任務）、`stage_task_id`、`agent_code`、`celery_task_id`：worker 執行任務期間
- promtail 讀 `/var/lib/docker/containers/*/*-json.log`（唯讀，**不掛 Docker socket**）。compose 對每個服務
  設定 `logging.options.labels`，Docker 把 `com.docker.compose.service`／`project` 寫進每行日誌的 `attrs`，
  promtail 轉成 Loki 標籤 `service`、`project`（只留 `jb-one`，其他 container 丟掉）、`stream`，
  api／worker 另有 `level`。
- `request_id` 等高基數欄位不做標籤，在 Grafana Explore 用 LogQL 查：
  ```
  {project="jb-one", service=~"api|worker"} | json | request_id="<Request ID>"
  ```
  「平台總覽」儀表板最下方有 Request ID 輸入框可直接查。
- **Docker Desktop（macOS／Windows）**：容器日誌檔在 Docker 的 VM 裡。`/var/lib/docker/containers`
  不在檔案分享清單時，Docker Desktop 會從 VM 掛載；若看不到日誌，確認 `DOCKER_CONTAINERS_DIR` 與
  Docker Desktop 的檔案分享設定。正式環境（Linux）不受影響。
- promtail 已在 2026-03 停止維護（Grafana 建議改用 Alloy）；這一版照規格先用 promtail，日後可換 Alloy
  而不影響應用端（應用只寫 stdout）。

## 監控元件掛掉時

api、worker 不 `depends_on` 任何監控服務，啟動時也不連 Prometheus／Loki（指標是被動讓 Prometheus 來抓，
日誌寫 stdout 由 promtail 讀檔）。`make monitoring-down` 或任一監控元件掛掉，平台的健康檢查與功能都不受影響；
promtail 恢復後會從 `positions.yaml` 記錄的位置接著送。

## 告警

自 #48 起，告警規則的閾值與開關在平台調整（`PATCH /api/v1/ops/alert-rules/{code}`），不改這個目錄：

```mermaid
flowchart LR
    T[(alert_rules)] --> OW["ops-worker<br/>產生規則檔"]
    OW -->|"寫 volume prometheus-rules"| F["/etc/prometheus-generated/<br/>jb-one-alert-rules.yml"]
    OW -->|"POST /-/reload"| P[Prometheus]
    F --> P
    P --> AM[Alertmanager]
    AM -->|"POST /api/v1/ops/alerts/webhook<br/>Bearer OPS_ALERT_WEBHOOK_TOKEN"| API[api → 異常紀錄]
```

- **平台規則**（服務不健康、5xx 比例、P95、佇列積壓、慢查詢、連線數、磁碟、成本異常）：ops-worker 依
  `alert_rules` 產生到 volume `prometheus-rules`（Prometheus 唯讀掛在 `/etc/prometheus-generated`），
  內容有變就 `POST /-/reload`（已開 `--web.enable-lifecycle`）；每 `OPS_RULES_SYNC_INTERVAL_SECONDS` 也會
  重新產生一次，reload 失敗會在下一次重試。`generated-default/` 是預設值的輸出，只供參考與
  `make monitoring-check`（promtool）驗證，Prometheus 不會載入它。
- **固定規則**（`rules/platform.yml`）：只剩監控元件（node-exporter、Alertmanager、Loki、promtail）自己的
  `JbOneMonitoringTargetDown`（severity low），平台以 alertname 建立異常紀錄。
- **Alertmanager**：全部送平台的告警 webhook（`send_resolved: true`），bearer token 由 compose config
  `alert_webhook_token`（＝`OPS_ALERT_WEBHOOK_TOKEN`）掛成檔案。平台負責去重、合併與通知；告警恢復只標記
  「來源已恢復」，異常紀錄要人關閉。靜音請用平台的靜音時段（`/api/v1/ops/silences`），Alertmanager 自己的
  silence 也可以用，但平台就不會收到、也不會留下紀錄。
- 內部事件（Agent 任務卡住、同一個 Agent 連續失敗、AI Gateway 熔斷、備份失敗）不經 Prometheus，由 worker 直接
  建立異常紀錄。說明見 `docs/OPERATIONS.md`〈異常紀錄與告警〉。

## 修改儀表板

儀表板由 provisioning 載入（`allowUiUpdates: false`），在 Grafana 介面修改不會存回檔案。要改請編輯
`grafana/dashboards/*.json`（可在介面調好後「Export → JSON」貼回來），`make monitoring-check` 驗證後
重新啟動 grafana。資料來源以 uid 引用：`prometheus`、`loki`、`alertmanager`。
