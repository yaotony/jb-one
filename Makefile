# 常用指令。docker 相關 target 需要先 `cp .env.example .env` 並修改密碼。
# 後端本機指令（*-local、test、lint）需要安裝 uv。

COMPOSE ?= docker compose
API_DIR := apps/api
UV_RUN := cd $(API_DIR) && uv run --frozen

.DEFAULT_GOAL := help
.PHONY: help up down logs ps migrate seed migrate-local seed-local seed-verify \
        install test test-templates test-unit lint format config gitea-admin-token \
        sandbox-images sandbox-images-push security-db-refresh monitoring-up monitoring-down monitoring-check \
        loadtest-up loadtest loadtest-down security-recheck \
        import-example-dsl import-example-dsl-local

help: ## 列出所有指令
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-16s %s\n", $$1, $$2}'

# ---- Docker Compose（開發） ----
up: ## 啟動 PostgreSQL、Redis、API、runtime、worker、sandbox-worker、Web、Gitea、registry（開發模式，背景執行；Web 在 http://127.0.0.1:3000、runtime 在 http://127.0.0.1:8001）；.env 的 COMPOSE_PROFILES=monitoring 時連監控一起
	ENGINE_VERSION=$$(git rev-parse HEAD 2>/dev/null || echo dev) $(COMPOSE) up -d --build

down: ## 停止並移除 container（保留資料 volume）
	$(COMPOSE) down

logs: ## 追蹤所有服務日誌
	$(COMPOSE) logs -f

ps: ## 查看服務與 healthcheck 狀態
	$(COMPOSE) ps

config: ## 驗證三份 compose 檔（開發與正式組合）
	$(COMPOSE) config --quiet
	$(COMPOSE) -f docker-compose.yml -f docker-compose.prod.yml config --quiet

migrate: ## 用 migrate 服務執行 alembic upgrade head（只有它拿得到 runtime 資料庫角色密碼；應用啟動不會自動 migrate）
	$(COMPOSE) run --rm migrate

seed: ## 用 migrate 服務執行冪等 seed（可重複執行；.env 的 SEED_ADMIN_* 只傳給它）
	$(COMPOSE) run --rm migrate python /srv/database/seeds/seed.py

import-example-dsl: ## 把 MVP 範例 DSL 匯入成某個 Project 的應用版本（PROJECT_ID=<uuid>）
	$(COMPOSE) run --rm api python /srv/database/seeds/import_example_dsl.py --project-id $(PROJECT_ID)

GITEA_ADMIN_USER ?= jb-one-admin
GITEA_ADMIN_EMAIL ?= jb-one-admin@jb-one.local

gitea-admin-token: ## 首次啟動 Gitea 後建立管理員（已存在則略過）並印出管理 token，填進 .env 的 GITEA_ADMIN_TOKEN
	@$(COMPOSE) exec -T gitea gitea admin user list --admin | awk 'NR>1 {print $$2}' | grep -qx '$(GITEA_ADMIN_USER)' \
		|| $(COMPOSE) exec -T gitea gitea admin user create --admin --username '$(GITEA_ADMIN_USER)' \
			--email '$(GITEA_ADMIN_EMAIL)' --random-password --must-change-password=false
	@echo "GITEA_ADMIN_TOKEN（只顯示這一次，請貼進 .env 後重啟 api 與 worker）："
	@$(COMPOSE) exec -T gitea gitea admin user generate-access-token --username '$(GITEA_ADMIN_USER)' \
		--token-name "jb-one-platform-$$(date +%Y%m%d%H%M%S)" --scopes all --raw

# ---- Docker Sandbox 的 base image（P4-c #51；在「sandbox-worker 連的那個 Docker」上執行，需要連網） ----
SANDBOX_PYTHON_IMAGE ?= jb-one/sandbox-python:3.13.18-1
SANDBOX_NODE_IMAGE ?= jb-one/sandbox-node:24.24-1
SANDBOX_SECURITY_IMAGE ?= jb-one/sandbox-security:2026.12-1
SANDBOX_REGISTRY ?= 127.0.0.1:$${REGISTRY_HOST_PORT:-5001}

sandbox-images: ## 建 Sandbox 的 python、node base image 與資安掃描 image（鎖版本、驗 checksum；tag 與 .env 的 SANDBOX_*_IMAGE 一致）
	docker build -f infrastructure/docker/sandbox-python.Dockerfile -t $(SANDBOX_PYTHON_IMAGE) infrastructure/docker
	docker build -f infrastructure/docker/sandbox-node.Dockerfile -t $(SANDBOX_NODE_IMAGE) infrastructure/docker
	docker build -f infrastructure/docker/sandbox-security.Dockerfile -t $(SANDBOX_SECURITY_IMAGE) infrastructure/docker

sandbox-images-push: sandbox-images ## 把三個 Sandbox image 推到內部 registry（預設開發用的 127.0.0.1:5001），其他主機用同一個 tag 拉取
	docker tag $(SANDBOX_PYTHON_IMAGE) $(SANDBOX_REGISTRY)/$(SANDBOX_PYTHON_IMAGE)
	docker tag $(SANDBOX_NODE_IMAGE) $(SANDBOX_REGISTRY)/$(SANDBOX_NODE_IMAGE)
	docker tag $(SANDBOX_SECURITY_IMAGE) $(SANDBOX_REGISTRY)/$(SANDBOX_SECURITY_IMAGE)
	docker push $(SANDBOX_REGISTRY)/$(SANDBOX_PYTHON_IMAGE)
	docker push $(SANDBOX_REGISTRY)/$(SANDBOX_NODE_IMAGE)
	docker push $(SANDBOX_REGISTRY)/$(SANDBOX_SECURITY_IMAGE)

security-db-refresh: ## 立刻更新弱點資料庫（Trivy DB，P5-c #74）：在 ops-worker 執行，平常由每日排程自動更新
	$(COMPOSE) exec ops-worker python -m jb_one_worker.security_db refresh

# ---- 監控（#45；profile monitoring，說明見 infrastructure/monitoring/README.md） ----
MONITORING_SERVICES := prometheus alertmanager grafana loki promtail postgres-exporter redis-exporter node-exporter

monitoring-up: ## 只啟動／更新監控元件（Grafana 在 http://127.0.0.1:3002）
	$(COMPOSE) --profile monitoring up -d $(MONITORING_SERVICES)

monitoring-down: ## 只停止監控元件（平台照常運作）
	$(COMPOSE) --profile monitoring stop $(MONITORING_SERVICES)

monitoring-check: ## promtool／amtool／loki 驗證監控設定、儀表板 JSON 格式（需要 docker）
	./scripts/check-monitoring.sh

# ---- 壓力測試與上線前資安複檢（#50；說明見 docs/OPERATIONS.md） ----
LOADTEST_PROJECT ?= jb-one-loadtest
LOADTEST_PROFILES ?=
LOADTEST_ADMIN_IDENTIFIER ?= admin
LOADTEST_ADMIN_PASSWORD ?= LoadTest-Admin-Passw0rd!
LOADTEST_ADMIN_EMAIL ?= loadtest-admin@example.com
LOADTEST_COMPOSE = COMPOSE_PROFILES=$(LOADTEST_PROFILES) $(COMPOSE) -p $(LOADTEST_PROJECT) \
	-f docker-compose.yml -f docker-compose.override.yml -f scripts/loadtest/docker-compose.loadtest.yml

loadtest-up: ## 啟動拋棄式壓測環境（專案 jb-one-loadtest：假 Provider、無 hot reload），migrate 並建立壓測管理員
	ENGINE_VERSION=$$(git rev-parse HEAD 2>/dev/null || echo dev) $(LOADTEST_COMPOSE) up -d --build --wait
	$(LOADTEST_COMPOSE) run --rm api alembic -c $(ALEMBIC_INI_CONTAINER) upgrade head
	$(LOADTEST_COMPOSE) run --rm -e SEED_ADMIN_EMAIL=$(LOADTEST_ADMIN_EMAIL) \
		-e SEED_ADMIN_PASSWORD='$(LOADTEST_ADMIN_PASSWORD)' api python /srv/database/seeds/seed.py

loadtest: ## 壓力測試（k6）：LOADTEST_VUS、LOADTEST_DURATION 等參數見 docs/OPERATIONS.md；報告在 loadtest-results/
	LOADTEST_ADMIN_IDENTIFIER='$(LOADTEST_ADMIN_IDENTIFIER)' LOADTEST_ADMIN_PASSWORD='$(LOADTEST_ADMIN_PASSWORD)' \
	LOADTEST_COMPOSE_PROJECT=$(LOADTEST_PROJECT) ./scripts/loadtest/run.sh

loadtest-down: ## 移除壓測環境的容器與資料 volume（-v）
	$(LOADTEST_COMPOSE) down -v --remove-orphans

security-recheck: ## 正式上線前資安複檢：權限矩陣、gitleaks、pip-audit、pnpm audit、端點暴露設定（清單見 docs/OPERATIONS.md）
	./scripts/security-recheck.sh

# ---- 不用 docker，直接在主機執行（需要 DATABASE_URL 等環境變數） ----
install: ## 安裝後端相依套件（依 uv.lock）
	cd $(API_DIR) && uv sync --frozen

migrate-local: ## 在主機執行 alembic upgrade head
	$(UV_RUN) alembic -c ../../database/alembic.ini upgrade head

seed-local: ## 在主機執行 seed
	$(UV_RUN) python ../../database/seeds/seed.py

import-example-dsl-local: ## 在主機把 MVP 範例 DSL 匯入成應用版本（PROJECT_ID=<uuid>）
	$(UV_RUN) python ../../database/seeds/import_example_dsl.py --project-id $(PROJECT_ID)

seed-verify: ## 執行 seed 兩次並比對結果（驗證冪等，需要 psql）
	./scripts/verify-seed-idempotent.sh

# ---- 品質檢查 ----
test: ## 執行後端 pytest（含 agent-engine、worker、application-dsl、generator/code、runtime、runtime/sandbox；沒有 PostgreSQL／Redis 時整合測試會 skip，模板工具鏈測試預設 skip）
	$(UV_RUN) pytest -q -rs

test-templates: ## 對渲染出的程式碼服務模板真的跑工具鏈（api：uv、ruff、mypy、pytest；page：pnpm、eslint、tsc、vitest）；需要 uv、Node 24、pnpm 10.15，第一次要連網
	cd $(API_DIR) && RUN_TEMPLATE_TOOLCHAIN=1 uv run --frozen pytest -q -rs -m toolchain ../generator/code/tests

PY_PATHS := . ../../database ../../integrations/llm ../../integrations/git ../../packages/application-dsl ../generator/code ../runtime/sandbox ../runtime/jb_one_runtime ../runtime/tests ../agent-engine ../worker

lint: ## ruff check、ruff format --check、mypy（api、database、integrations/llm、integrations/git、application-dsl、generator/code、runtime、runtime/sandbox、agent-engine、worker）
	$(UV_RUN) ruff check $(PY_PATHS)
	$(UV_RUN) ruff format --check $(PY_PATHS)
	$(UV_RUN) mypy .
	$(UV_RUN) mypy ../../database/seeds ../../database/migrations/env.py ../../database/migrations/versions
	$(UV_RUN) mypy ../../integrations/llm ../../integrations/git ../../packages/application-dsl ../generator/code ../runtime/sandbox ../runtime/jb_one_runtime ../runtime/tests ../agent-engine ../worker

format: ## 自動排版
	$(UV_RUN) ruff format $(PY_PATHS)
	$(UV_RUN) ruff check --fix $(PY_PATHS)

# ---- 資料庫備份與還原演練（#46，說明見 docs/OPERATIONS.md「備份與還原」） ----
.PHONY: backup-now restore-drill backup-gitea-now restore-gitea-drill backup-registry-now restore-registry-drill

backup-now: ## 立即備份一次平台資料庫（在 ops-worker container 同步執行，寫 backup_runs）
	$(COMPOSE) run --rm ops-worker python -m jb_one_worker.backups run

restore-drill: ## 還原演練：臨時 PostgreSQL 還原最近一次備份、比對資料表與筆數，報告存到 restore-drill-reports/
	./infrastructure/deployment/restore-drill.sh

backup-gitea-now: ## 立即打包一次 Gitea（P7-h #60；在 gitea-backup-worker 以 uid 1000 唯讀讀取 gitea-data／gitea-config，寫 backup_runs kind=gitea）
	$(COMPOSE) run --rm --no-deps ops-worker python -m jb_one_worker.backups gitea-prepare
	$(COMPOSE) run --rm gitea-backup-worker python -m jb_one_worker.backups gitea

restore-gitea-drill: ## Gitea 還原演練（P7-h #60）：解到臨時 volume、比對 repo 數、啟臨時 Gitea，報告存到 restore-drill-reports/
	./infrastructure/deployment/restore-gitea-drill.sh

backup-registry-now: ## 立即打包一次內部 registry（#159；在 registry-backup-worker 唯讀讀取 registry-data，寫 backup_runs kind=registry）
	$(COMPOSE) run --rm --no-deps ops-worker python -m jb_one_worker.backups registry-prepare
	$(COMPOSE) run --rm registry-backup-worker python -m jb_one_worker.backups registry

restore-registry-drill: ## registry 還原演練（#159）：解到臨時 volume、啟臨時 registry、逐一確認 app_versions 的 digest，報告存到 restore-drill-reports/
	bash ./infrastructure/deployment/restore-registry-drill.sh
