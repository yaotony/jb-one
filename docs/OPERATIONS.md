# 維運手冊

本文件由 P7-g（#50）建立。Phase 7 其他票（監控操作、告警處理、備份與還原、災難復原演練）之後在這裡增加段落。
目前有兩段：[效能測試](#效能測試)、[正式上線前資安複檢清單](#正式上線前資安複檢清單)。

## 效能測試

用一個指令對測試環境跑壓力測試，拿到一份與規格目標比對的 Markdown 報告。

規格目標（規格書 3.2）：**100 同時使用者、10 同時 AI 任務、API P95 < 500 ms、頁面 P95 < 3 秒**。

### 工具：k6

選 k6（不用 locust）：單一執行檔、腳本是 JavaScript、一台機器就能產生 100 人等級的負載，內建 P50／P95／P99 與閾值；
不需要在專案裡再多一套 Python 相依。主機沒有安裝 k6 時，`run.sh` 自動改用 docker image（`grafana/k6:2.4.0`，
`LOADTEST_K6_IMAGE` 可換），所以只要有 docker 就能跑。

檔案（都在 `scripts/loadtest/`）：

| 檔案 | 用途 |
|---|---|
| `loadtest.js` | k6 腳本：情境、指標、閾值、暖機、建立與停用測試帳號 |
| `run.sh` | 入口：檢查環境、啟動 k6、同時取樣容器資源（`docker stats`）、呼叫 `report.py` |
| `report.py` | 把 k6 摘要與資源取樣整理成 Markdown，並與規格目標比對（只用標準函式庫，測試在 `apps/api/tests/test_loadtest_config.py`） |
| `docker-compose.loadtest.yml` | 拋棄式壓測環境的 compose 疊加檔（假 Provider、無 hot reload、放寬 rate limit） |

### 怎麼跑

```bash
# 1. 啟動拋棄式壓測環境（compose 專案 jb-one-loadtest，與開發環境互不影響）；需要 .env
make loadtest-up

# 2. 壓測（預設 20 人、2 分鐘）；報告在 loadtest-results/<編號>/report.md
make loadtest
LOADTEST_VUS=100 LOADTEST_DURATION=10m make loadtest     # 規格規模

# 3. 清掉容器與資料（含 volume）
make loadtest-down
```

開發環境已占用 `8000`、`3000`、`5432`、`6379` 時，先設定別的主機 port 再 `make loadtest-up`（`run.sh` 讀同一組變數）：

```bash
export API_HOST_PORT=28000 WEB_HOST_PORT=23000 POSTGRES_HOST_PORT=25432 REDIS_HOST_PORT=26379
make loadtest-up && make loadtest
```

對**既有的測試環境**壓測（不用 `loadtest-up`）：設 `LOADTEST_BASE_URL`、`LOADTEST_WEB_URL` 與管理員帳號，
環境必須是非 production（假 Provider 要開得起來，見下），且 rate limit 要放寬（見下）。

結束碼：`0` 全部達標、`1` 有項目不達標（**含規模未達 100 人**）、`2` 前置檢查或 k6 本身失敗。

### 參數（環境變數，全部有預設值）

| 變數 | 預設 | 說明 |
|---|---|---|
| `LOADTEST_VUS` | `20` | 同時使用者數（依情境比例分配；規格目標 100） |
| `LOADTEST_DURATION` | `2m` | 持續時間（k6 格式），不含爬升 |
| `LOADTEST_RAMP_UP` | `10s` | 爬升時間 |
| `LOADTEST_AI_TASKS` | `10` | 同時送出的 AI 任務數（另外的 VU，不計入同時使用者） |
| `LOADTEST_AI_ROUNDS` | `2` | AI 任務情境重複幾輪 |
| `LOADTEST_AI_TIMEOUT_SECONDS` | `120` | 單一 AI 任務等待上限 |
| `LOADTEST_SSE_HOLD_SECONDS` | `30` | 每次 SSE 連線保持幾秒 |
| `LOADTEST_THINK_MIN_SECONDS`／`MAX` | `1`／`3` | 使用者操作之間的停頓 |
| `LOADTEST_API_P95_MS`／`LOADTEST_PAGE_P95_MS` | `500`／`3000` | 判定門檻（規格值） |
| `LOADTEST_WARMUP` | `true` | 量測前先暖機（見下）；`false` 可量到冷啟動 |
| `LOADTEST_BASE_URL` | `http://127.0.0.1:${API_HOST_PORT:-8000}` | API 位址 |
| `LOADTEST_WEB_URL` | `http://127.0.0.1:${WEB_HOST_PORT:-3000}` | Web 位址；設成空字串就不測 Web 頁面 |
| `LOADTEST_ADMIN_IDENTIFIER`／`LOADTEST_ADMIN_PASSWORD` | `make` 預設 `admin`／拋棄式密碼 | 建立測試帳號用的管理員；`make loadtest-up` 會用同一組建立 |
| `LOADTEST_COMPOSE_PROJECT` | `jb-one-loadtest` | 取樣 `docker stats` 的 compose 專案；對遠端環境壓測時取不到資源資料，報告會註明 |
| `LOADTEST_K6` | `auto` | `auto`（有 k6 用 k6，否則 docker）、`local`、`docker` |
| `LOADTEST_OUTPUT_DIR` | `loadtest-results/<編號>` | 報告、k6 摘要（`summary.json`）、資源取樣（`docker-stats.jsonl`） |

壓測環境（`docker-compose.loadtest.yml`）另有：`LOADTEST_API_WORKERS`（uvicorn 程序數，預設 1）、
`LOADTEST_AI_DELAY_SECONDS`（假 Provider 每次呼叫的延遲，預設 1 秒）、`LOADTEST_AI_MONTHLY_BUDGET_TWD`、
`LOADTEST_*_RATE_LIMIT_*`（登入與 refresh 的限流，預設放寬到 1,000,000）、`LOADTEST_PROFILES`（要連監控一起起就設 `monitoring`）。

### 情境

`LOADTEST_VUS` 依比例分配給下列情境（每個 VU 屬於一個情境，操作之間有 1～3 秒停頓）：

| 情境 | 比例 | 內容 |
|---|---|---|
| login | 10% | `POST /auth/login`（含 Argon2id 密碼驗證） |
| dashboard | 25% | Dashboard 頁：Web HTML、`GET /auth/me`、`GET /dashboard/summary` 並行 |
| users | 15% | 使用者管理頁：Web HTML、`GET /users`（分頁、排序）並行 |
| conversation | 25% | 建立對話、送出訊息 |
| sse | 15% | 取得 ticket 後保持專案 SSE 連線 `LOADTEST_SSE_HOLD_SECONDS` 秒 |
| web | 10% | Web 各頁 HTML（登入、Dashboard、專案） |
| ai_tasks | 固定 `LOADTEST_AI_TASKS` 個 VU | 每個 VU 建立對話、`POST /ai/generate`、取 ticket 以 SSE 等到任務結束、再查任務狀態必須是 `succeeded`；與一般流量同時進行 |

帳號：`setup` 用管理員建立 `LOADTEST_VUS + LOADTEST_AI_TASKS + 5` 個 `project_owner` 帳號（員工編號 `LT<編號>-n`，各自一個專案）、
預先登入取得 token（所以登入情境以外的流量不會被登入成本干擾）；`teardown` 把帳號停用（平台沒有刪除使用者的功能）。
`make loadtest-down` 會連資料一起移除。

量測方式：

- **頁面載入**＝瀏覽器並行載入該頁的 HTML 與它呼叫的 API，取最慢的那個請求的時間。
- **SSE 保持**：k6 的 HTTP 要等回應結束才回傳，所以以 timeout 當作「保持了這麼久」：撐到指定秒數才逾時算成功，
  伺服器提早結束或回錯誤算失敗。k6 會把這種逾時印成 `Request Failed ... request timeout` 警告，是預期的。
  任務事件串流則是任務結束後由伺服器關閉，所以那個請求回來就代表任務結束。
- **容器資源**：`run.sh` 每 5 秒 `docker stats --no-stream` 取樣一次（只針對 `LOADTEST_COMPOSE_PROJECT`）；CPU 是 docker 的百分比，100% 代表用滿一顆核心。
- 失敗的請求最多印 20 筆（`LOADTEST_MAX_FAILURE_LOGS`）在 k6 輸出，方便對照伺服器日誌。

### 判定與報告

`report.py` 產出 Markdown：每個操作的請求數、錯誤率、P50／P95／P99、容器 CPU 與記憶體，以及下表的通過／不通過。

| 項目 | 通過條件 |
|---|---|
| 同時使用者 | `LOADTEST_VUS` ≥ 100（縮小規模時依規格判不通過，報告會註明延遲數字不能代表 100 人） |
| API P95 | 每一個 API 操作的 P95 < 500 ms |
| 頁面 P95 | 每一個頁面的 P95 < 3 秒（沒有設定 `LOADTEST_WEB_URL` 時標「未測」） |
| 同時 AI 任務 | 至少 10 個同時送出，全部在上限內以 `succeeded` 結束 |
| SSE 連線保持 | 100% 保持到指定秒數 |
| 錯誤率 | API 請求的 HTTP 錯誤率 < 1% |

整體「通過」＝沒有任何項目不通過，且至少有一項實測。

### 假 Provider

壓測不能呼叫真的模型（會花錢、也量不到平台本身）。`AI_FAKE_PROVIDER=true` 讓 api 與 worker 的 AI Gateway 改用
`jb_one_llm.providers.loadtest.LoadTestProvider`：呼叫、用量、成本、熔斷、日誌都照正常流程記錄，只是回應固定
（需求分析 Agent 呼叫 `submit_requirements`，內容用 `jb_one_agents.testing.sample_requirements()`）、每次延遲 `AI_FAKE_PROVIDER_DELAY_SECONDS`（預設 1 秒）、
用量固定 100／200 token。

| 變數 | 預設 | 說明 |
|---|---|---|
| `AI_FAKE_PROVIDER` | `false` | 啟用假 Provider。**`APP_ENV=production` 時設成 `true` 會讓 api、worker 啟動失敗**；prod compose 另外固定寫死 `false` |
| `AI_FAKE_PROVIDER_DELAY_SECONDS` | `1` | 每次模型呼叫的模擬延遲（0～60 秒） |

只有 `make loadtest-up` 的疊加檔會把它打開；基底、開發與 prod compose 都是關閉。

### 放寬的設定（只限壓測環境）

壓測環境相對於開發環境的差別（`docker-compose.loadtest.yml`）：假 Provider；不使用 `--reload`／`watchfiles`（輪詢檔案變動本身就吃 CPU）；
登入與 refresh 的 rate limit 放寬（壓測從同一個 IP 用大量帳號登入，否則會被正常的防護擋下）；每月 AI 預算調高。
**這些放寬值不可帶到正式環境。** 資安複檢清單有對應的檢查項目。

### CI

`.github/workflows/loadtest.yml` 只能手動觸發（Actions → Run workflow，`workflow_dispatch`），不在 PR 或 `main` 的必跑流程：
`loadtest` job 在 runner 上 `make loadtest-up`、`make loadtest`，報告寫進 job summary 並上傳 artifact；
`security-recheck` job 跑 `scripts/security-recheck.sh`。可選參數：同時使用者數、持續時間、要跑哪些 job。
GitHub 標準 runner 只有 4 vCPU，100 人的結果僅供參考，正式驗收請在規格相當的測試主機上跑。

### 本機實測紀錄（2026-12-25，P7-g）

**環境**：MacBook（Docker Desktop，VM 10 vCPU、7.7 GiB），`make loadtest-up` 的拋棄式環境（api 單一 uvicorn 程序、worker 並行 4、PostgreSQL 18、Redis 8，
假 Provider 延遲 1 秒）；k6 以 docker image 在同一台機器上執行，所以**負載產生器與被測系統共用同一台機器的 CPU**，
而且這台機器同時有其他專案的容器與工作在跑（報告開頭的 load average 就是用來標示這件事：安靜時約 3～6，忙碌時 10 以上）。
絕對數字因此偏悲觀、起伏也大，不等於正式主機的表現；正式驗收請在規格相當、沒有其他工作的測試主機上跑 `LOADTEST_VUS=100 LOADTEST_DURATION=10m`。

**規模**：先依規定縮小規模跑 20 人 × 2 分鐘（爬升 10 秒），再另外跑完整規格人數 100 人 × 2 分鐘（沒有拉到 10 分鐘）。

| 執行 | 規模 | 測試機 load avg（開始） | API P95 最慢的操作 | 頁面 P95 最慢 | AI 任務 | SSE 保持 | 錯誤率 | 整體 |
|---|---|---|---|---|---|---|---|---|
| formal20b | 20 人 × 2 分鐘 | 未記錄 | 建立 AI 任務 329 ms | 41 ms | 20/20 | 13/13 | 0.00% | 不通過（僅因 20 < 100 人） |
| formal20c | 20 人 × 2 分鐘 | 10.7 | 建立 AI 任務 727 ms | 52 ms | 18/20 | 13/13 | 0.15% | 不通過（見下） |
| after100c | 100 人 × 2 分鐘 | 6.5 | 建立 AI 任務 259 ms | 25 ms | 20/20 | 68/68 | 0.00% | **通過** |
| after100d | 100 人 × 2 分鐘 | 3.7 | 建立 AI 任務 240 ms | 16 ms | 20/20 | 68/68 | 0.00% | **通過** |

- 20 人兩次「不通過」的原因：規模未達 100 人是規格判定使然（報告第一欄）；formal20c 另外是測試機負載 10 以上時 k6 自己連線逾時
  （`dial: i/o timeout`，1 筆建立對話失敗，連帶兩個 AI 任務沒送出），不是平台回錯誤。
- 100 人 × 2 分鐘（after100d，測試機相對安靜）各操作的延遲：

  | 操作 | 請求數 | P50 | P95 | P99 |
  |---|---:|---:|---:|---:|
  | 登入 | 602 | 48 ms | 89 ms | 155 ms |
  | 取得登入者 | 1555 | 5 ms | 14 ms | 24 ms |
  | Dashboard 摘要 | 1555 | 5 ms | 15 ms | 28 ms |
  | 使用者列表 | 936 | 6 ms | 16 ms | 38 ms |
  | 建立對話 | 811 | 8 ms | 30 ms | 122 ms |
  | 送出訊息 | 791 | 7 ms | 19 ms | 34 ms |
  | 建立 AI 任務（受理） | 20 | 113 ms | 240 ms | 257 ms |
  | 取得 SSE ticket | 88 | 5 ms | 35 ms | 48 ms |
  | 查詢任務狀態 | 20 | 15 ms | 23 ms | 27 ms |

  AI 任務 20/20 成功，送出到結束 P50 4.45 s／P95 6.66 s（10 個同時、worker 並行 4、含排隊與 1 秒假延遲）；SSE 68/68 保持 30 秒；
  容器資源：api CPU 平均 85%（尖峰 651%，是登入的 Argon2id 同時運算）、記憶體 213～475 MiB；postgres 平均 6%、173～188 MiB；
  redis 平均 0.5%、11～13 MiB；web 平均 6%、130～170 MiB；worker 平均 6%、630 MiB。
- 同一台測試機忙碌時（load average 15 以上）的 100 人執行（after100b）：登入 P95 5.7 s、其餘 API P95 2～6 s、錯誤率約 1%，
  但 AI 任務仍全部完成。這說明結果對測試機負載很敏感，也是報告要記 load average 的原因。
- 結論：在安靜的測試機上，100 人、10 個同時 AI 任務可以達到 API P95 < 500 ms 與頁面 P95 < 3 s（頁面是 Next.js 的 HTML 加 API，沒有量到瀏覽器端渲染）。
  容量餘裕沒有量：沒有往上加壓到出現瓶頸，也沒有跑 10 分鐘以上的長時間測試。

### 調校紀錄（改了什麼、前後數字）

| # | 發現 | 處置 | 前 → 後 |
|---|---|---|---|
| 1 | 資料庫連線池只有 SQLAlchemy 預設 5＋10，100 人時請求在池子前排隊，P95 之外的尾端特別長 | 新增 `DATABASE_POOL_SIZE`／`DATABASE_MAX_OVERFLOW`（程式碼預設不變 5／10），compose 預設改 20／20 | 100 人 90 秒、各跑兩次（含暖機前的腳本版本）：登入 P95 770 ms／1.97 s → 555 ms／359 ms，取得登入者 288／851 ms → 170／83 ms，建立對話 504 ms／1.92 s → 423／162 ms。腳本修正後 100 人 2 分鐘 P99：登入 785 → 326 ms、取得登入者 395 → 144 ms、使用者列表 407 → 200 ms、建立對話 423 → 202 ms（P95 兩者都通過，差異落在雜訊內） |
| 2 | `POST /ai/generate` 與重新執行任務在 event loop 上同步呼叫 Celery `delay()`（建立 broker 連線、送訊息）；10 個同時送出時互相卡住，冷啟動時尤其明顯 | 改成 `await asyncio.to_thread(...)`（行為不變，AI 任務相關測試 40 個全過） | 建立 AI 任務 P95：未暖機的第一批 1.24～1.66 s；暖機後、改前 490 ms（20 人）／585 ms（100 人）；改後 329 ms（20 人）／240～259 ms（100 人） |
| 3 | 量測方法造成人為尖峰：所有 VU 在第一秒同時建專案（建立專案 P95 1.15 s）；第一批 AI 任務吃到冷啟動 | 壓測腳本：專案改在 setup 建立、量測前先暖機（`LOADTEST_WARMUP=false` 可量冷啟動） | 不是平台調校，是讓數字反映穩態；建立專案不再列入情境 |
| 4 | uvicorn 程序數 1 → 4 | **沒有採用**：取得登入者 P95 258 → 216 ms、建立對話 623 → 390 ms，但登入 801 → 1020 ms，兩次量測落在雜訊內；且多程序下 `/metrics` 需要 multiprocess 目錄（api 尚未支援） | 壓測環境保留 `LOADTEST_API_WORKERS` 供之後驗證 |

調校 #1、#2 之前的第一次探索（100 人、2 分鐘、連線池 5＋10、無暖機）：登入 P95 1.05 s、取得登入者 501 ms、Dashboard 摘要 509 ms、
使用者列表 534 ms、建立對話 978 ms，整體不通過；其餘數字見上表。

### 發現但這次沒處理

- **登入的 Argon2id 是 CPU 大戶**：100 人時 api CPU 尖峰 600% 以上，登入同時進行時其他請求的尾端延遲會被拉高。
  參數屬資安決策（RFC 9106），沒有為了效能調低；若要改善，方向是限制同時驗證數或獨立登入程序。壓測的登入比例（10% 的 VU 持續登入）遠高於實際使用，屬保守設計。
- 實測的 API 是單一 uvicorn 程序。若正式環境需要更高餘裕，再評估多程序（連同 `/metrics` 的 multiprocess 支援）。
- k6 與被測系統同機、測試機有其他工作：數字有 ±2～3 倍的起伏，需要在專用測試主機重跑後再當成驗收依據。
- 沒有量到瀏覽器端渲染時間（k6 不執行 JavaScript）；頁面 P95 是 HTML 加 API 的並行載入時間。

### 清理

`make loadtest-down` 移除容器與 volume；`loadtest-results/` 在 `.gitignore`。本次實測結束後已執行，沒有留下臨時容器或資料。

## 正式上線前資安複檢清單

上線前（以及每次大改之後）照這份清單走一遍：能自動化的由 `scripts/security-recheck.sh` 執行，其餘人工逐項確認並簽核。
資安現況與已知風險在 [`SECURITY.md`](SECURITY.md)。

### 自動檢查：`make security-recheck`

```bash
# 權限矩陣測試需要「全新、可丟棄」的 PostgreSQL（先 alembic upgrade head）與 Redis：
# 測試會建立帳號與資料，部分測試假設資料庫是空的（例如稽核 action 清單），已有資料的庫會誤報失敗
export DATABASE_URL=postgresql+asyncpg://user:pass@127.0.0.1:5432/jb_one_test REDIS_URL=redis://:pass@127.0.0.1:6379/0
make security-recheck
./scripts/security-recheck.sh --base-url https://jb-one.example.com --nginx-conf /etc/nginx/conf.d --strict --report recheck.md
```

輸出每一項的 `[通過]`／`[失敗]`／`[略過]` 與原因，最後一行統計；有任何失敗結束碼為 1，`--strict` 會把「略過」也視為失敗（上線前最後一次請加）。
`--skip <項目>` 可跳過單項（`permission-matrix`、`gitleaks`、`pip-audit`、`pnpm-audit`、`compose`、`nginx`、`live`）。

| 項目 | 做什麼 | 失敗代表 |
|---|---|---|
| 權限矩陣回歸測試 | 以 `REQUIRE_SERVICES=1` 跑 Phase 1 權限矩陣（七個內建角色 × users／departments／roles 端點）與專案、對話、AI 任務、指標端點的權限測試 | 某個角色能做不該做的事，或服務連不上（不會因為 skip 而假通過） |
| Secret 掃描 | `gitleaks git --redact`：掃 repo 裡所有 ref 的完整歷史（與 CI 相同；在多個 worktree 並存的本機，其他分支的測試範本也會被掃到，上線前請在乾淨的 clone 跑） | 歷史中有疑似密碼、token、金鑰；要輪替並清除歷史 |
| Python 相依弱點 | `pip-audit`（版本與 CI 相同），依 `uv.lock` | 有已知弱點的套件，升級或評估後記錄例外 |
| 前端相依弱點 | `pnpm audit --prod --audit-level high` | 有 high 以上的弱點 |
| Compose 暴露面 | `scripts/check-compose.sh`（PostgreSQL／Redis 不發布 port、prod 固定 tag、無 privileged／Docker socket、監控只有 Grafana 綁 127.0.0.1）；另確認 prod 組合 `AI_FAKE_PROVIDER=false`、`APP_ENV=production`、`AUTH_COOKIE_SECURE=true`、內部服務沒有發布 port | 有內部服務對主機開放，或壓測用的設定被帶進正式組合 |
| Nginx 暴露面 | 掃 `infrastructure/nginx`（或 `--nginx-conf` 指定的正式設定）：有 `proxy_pass` 的設定必須擋掉 `/metrics`（`deny all` 或 `return 403／404`），且不可公開 `/health`（含版本與環境名稱，只開 `/health/live`） | 指標或版本資訊經反向代理公開。**目前 repo 還沒有 Nginx 設定（`infrastructure/nginx` 只有 README），這一項會顯示「略過」，上線前必須以 `--nginx-conf` 指向正式設定** |
| 已部署環境探測 | 指定 `--base-url` 才做：`/metrics` 無 token 與錯誤 token 都被拒（403／404）、`/health` 沒有洩漏版本與環境、`/docs` 關閉（404）、`/health/live` 200 | 實際對外的服務與設定不一致 |

**2026-12-26 本機跑一次的結果**（本分支，`--skip nginx`：repo 尚無 Nginx 設定）：

| 項目 | 結果 |
|---|---|
| 權限矩陣回歸 | 通過（全新資料庫，124 個測試）。第一次指到已有壓測資料的資料庫時 `test_audit_logs_api` 誤報失敗，所以文件要求全新資料庫 |
| Secret 掃描 | 本機失敗：31 筆，全部在 `apps/generator` 的測試範本與測試（其他分支／worktree 的簽章測試用假金鑰，被 `generic-api-key` 規則誤判），不在本分支；上線前在乾淨 clone 重跑，並決定要加 `.gitleaks.toml` 白名單或改測試資料 |
| Python 相依弱點 | **失敗：`pillow 13.0.0`（CVE-2026-137940）有已知弱點**，需升級（本票沒有改相依套件，待處理） |
| 前端相依弱點 | 通過（`--prod`，無 high 以上） |
| Compose 暴露面 | 通過 |
| 已部署環境探測 | 對開發環境探測時失敗（`/health` 洩漏版本、`/docs` 開啟），符合預期：開發環境不是 production；對 production 才有意義 |

### 人工項目

以下無法由腳本判斷，逐項確認後在「確認人」欄簽名、記下日期。

| 類別 | 項目 | 怎麼確認 | 確認人／日期 |
|---|---|---|---|
| HTTPS | 全站只走 HTTPS：HTTP 一律 301 到 HTTPS；憑證有效、不會在 30 天內到期；TLS 只開 1.2 以上；有 HSTS（`Strict-Transport-Security`） | `curl -I http://…`、`curl -I https://…`、SSL Labs 或 `openssl s_client` | |
| HTTPS | Grafana 若對外：經反向代理＋HTTPS（直接綁 `127.0.0.1:3001` 不對外） | 外部網段連 3001 應連不到 | |
| Cookie | refresh token cookie 為 `Secure`、`HttpOnly`、`SameSite=Strict`、路徑 `/api/v1/auth`，名稱 `jb_one_refresh`；prod 的 `AUTH_COOKIE_SECURE` 固定 `true` | 登入後看瀏覽器開發者工具的 Cookie 欄位；前端與 API 必須同站（same-site），否則 refresh 帶不到 cookie | |
| Cookie | SSO 的 state cookie 為 `HttpOnly`、`SameSite=Lax`，callback 結束後清除 | 走一次 Entra 登入 | |
| Grafana 帳號 | 已換掉預設密碼（`GRAFANA_ADMIN_PASSWORD` 不是範例值，且密碼只在第一次建立 volume 時生效，之後要用 `grafana cli admin reset-admin-password`）；只有 IT Admin 有帳號；不允許註冊與匿名存取；沒有多餘的 org 與 API key | 登入 Grafana 看 Administration → Users；試匿名存取 | |
| webhook 來源限制 | 所有接收 webhook 的端點（P7-c 的 Alertmanager → 平台告警 webhook、Gitea webhook、Teams／Email 通知回呼）都有：共享密鑰或簽章驗證、來源 IP 限制（只允許內部網段或對方公布的 IP）、請求大小與頻率限制、失敗寫稽核 | 用錯誤密鑰與非允許來源各打一次，應被拒絕並留下紀錄 | |
| 密鑰 | `.env` 內沒有任何範例值（`change-me…`、`dev-only…`）：`POSTGRES_PASSWORD`、`REDIS_PASSWORD`、`JWT_SECRET`（≥ 32 字元）、`METRICS_TOKEN`、`GRAFANA_ADMIN_PASSWORD`、`ENTRA_CLIENT_SECRET`、`SEED_ADMIN_PASSWORD`（建完初始管理員後改密碼或清除） | 人工核對；`SECURITY.md` 記載後端不會拒絕 `change-me` 開頭的密碼 | |
| 壓測殘留 | 正式環境沒有壓測用設定：`AI_FAKE_PROVIDER=false`、rate limit 為預設（`LOGIN_RATE_LIMIT_*`、`REFRESH_RATE_LIMIT_*`）、`AI_MONTHLY_BUDGET_TWD` 是核定值；沒有 `LT…` 開頭的測試帳號 | 看 `docker compose config` 的輸出與使用者列表 | |
| 網路 | 防火牆只對外開 443（及必要的 80 轉址）；PostgreSQL、Redis、Prometheus、Alertmanager、Loki 沒有任何對外 port；只有 Grafana 在 `127.0.0.1` | 從外部網段做 port scan | |
| 指標 | `METRICS_ALLOWED_CIDRS` 只含監控網段；`METRICS_TOKEN` 已換成正式值並同步給 Prometheus；Nginx 擋掉 `/metrics` | 外部 `curl https://…/metrics` 回 403／404 | |
| 帳號 | System Admin 只有必要人數；已停用離職與測試帳號；SSO 綁定名單正確（ADR-0013，不自動建帳號） | 使用者管理頁 | |
| 資料庫 | 平台使用受限 DB Role，而非 PostgreSQL 超級使用者（`SECURITY.md` 的已知風險，上線前處理或簽核接受風險） | `\du` 與連線字串 | |
| 備份 | 資料庫與 Gitea 備份已排程並做過還原演練（P7-d 完成後） | 看備份紀錄與演練報告 | |
| 稽核 | 稽核日誌（`audit_logs`）可查、append-only 觸發器存在；試跑一次登入失敗、權限變更，確認有紀錄 | 稽核頁 | |
| Agent 邊界 | Agent 讀不到應用正式資料（ADR-0004）；模型呼叫只經 AI Gateway；正式發布需人工核准（ADR-0008） | 抽測一個應用的發布流程 | |

### 簽核

| 日期 | 版本（git tag／commit） | 自動檢查結果（附 `--report` 檔） | 人工項目 | 簽核人 |
|---|---|---|---|---|
| | | | | |

