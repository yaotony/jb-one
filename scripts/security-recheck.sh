#!/usr/bin/env bash
# 正式上線前資安複檢（#50）：把能自動化的檢查接成一個可重複執行的腳本，輸出通過／失敗清單。
# 人工項目（HTTPS、Cookie、Grafana 帳號、webhook 來源限制）在 docs/OPERATIONS.md「正式上線前資安複檢清單」。
#
# 用法：
#   DATABASE_URL=postgresql+asyncpg://... REDIS_URL=redis://... ./scripts/security-recheck.sh [選項]
#   選項：
#     --base-url URL      對已部署的環境加做 /metrics、健康端點的實際探測（可用 SECURITY_RECHECK_BASE_URL）
#     --nginx-conf PATH   要檢查的 Nginx 設定檔或目錄（可重複；預設掃 infrastructure/nginx）
#     --skip NAME         跳過某一項（permission-matrix、gitleaks、pip-audit、pnpm-audit、compose、nginx、live），可重複
#     --report FILE       另存 Markdown 清單
#     --strict            「略過」也視為失敗（上線前最後一次請用這個）
#
# 權限矩陣測試需要「可丟棄」的 PostgreSQL 與 Redis（DATABASE_URL、REDIS_URL；測試會建立帳號與資料，
# 不要指到正式資料庫）。REQUIRE_SERVICES=1：連不上就失敗，不會因為 skip 而假通過。
# 結束碼：0 全部通過（或只有略過）；1 有失敗；2 用法錯誤。
# shellcheck disable=SC2329 # check_* 函式由 run_check 間接呼叫
set -uo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 2
root="$(pwd)"

PIP_AUDIT_VERSION="${PIP_AUDIT_VERSION:-2.10.1}"
base_url="${SECURITY_RECHECK_BASE_URL:-}"
report=""
strict=0
nginx_paths=()
skips=" "

while (($# > 0)); do
  case "$1" in
    --base-url) base_url="${2:?--base-url 需要網址}"; shift 2 ;;
    --nginx-conf) nginx_paths+=("${2:?--nginx-conf 需要路徑}"); shift 2 ;;
    --skip) skips="${skips}${2:?--skip 需要項目名稱} "; shift 2 ;;
    --report) report="${2:?--report 需要檔名}"; shift 2 ;;
    --strict) strict=1; shift ;;
    -h|--help) sed -n '2,20p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) echo "未知選項：$1" >&2; exit 2 ;;
  esac
done
((${#nginx_paths[@]} > 0)) || nginx_paths=("$root/infrastructure/nginx")

results=() # 每筆：狀態|名稱|說明
record() { results+=("$1|$2|$3"); printf '  [%s] %s：%s\n' "$1" "$2" "$3"; }
skipped() { [[ "$skips" == *" $1 "* ]]; }

run_check() { # run_check <key> <名稱> <函式>
  local key="$1" title="$2" fn="$3"
  if skipped "$key"; then
    record 略過 "$title" "以 --skip $key 略過"
    return
  fi
  echo "== $title"
  "$fn" "$title"
}

# ---------------------------------------------------------------- 1. 權限矩陣
PERMISSION_TESTS=(
  tests/test_admin_permission_matrix.py tests/test_permissions.py tests/test_roles_api.py
  tests/test_departments_api.py tests/test_users_api.py tests/test_audit_logs_api.py
  tests/test_projects.py tests/test_conversations.py tests/test_ai_task_admin.py
  tests/test_ai_task_controls.py tests/test_metrics_endpoint.py
)
check_permission_matrix() {
  if [[ -z "${DATABASE_URL:-}" || -z "${REDIS_URL:-}" ]]; then
    record 失敗 "$1" "需要 DATABASE_URL 與 REDIS_URL（指向可丟棄的測試 PostgreSQL／Redis），否則整合測試會被略過而假通過"
    return
  fi
  command -v uv >/dev/null || { record 失敗 "$1" "找不到 uv"; return; }
  local out
  if out="$(cd apps/api && REQUIRE_SERVICES=1 uv run --frozen pytest -q -rs "${PERMISSION_TESTS[@]}" 2>&1)"; then
    record 通過 "$1" "$(tail -n 1 <<<"$out")"
  else
    record 失敗 "$1" "pytest 失敗：$(tail -n 3 <<<"$out" | paste -sd' ' -)"
  fi
}

# ---------------------------------------------------------------- 2. secret 掃描
check_gitleaks() {
  command -v gitleaks >/dev/null || { record 失敗 "$1" "找不到 gitleaks（brew install gitleaks；CI 用 8.30.1）"; return; }
  local out
  if out="$(gitleaks git --redact --exit-code 1 --no-banner . 2>&1)"; then
    record 通過 "$1" "完整 git 歷史沒有發現 secret"
  else
    record 失敗 "$1" "發現疑似 secret（以 gitleaks git --redact --verbose . 查看）：$(tail -n 2 <<<"$out" | paste -sd' ' -)"
  fi
}

# ---------------------------------------------------------------- 3. 相依套件弱點
check_pip_audit() {
  command -v uv >/dev/null || { record 失敗 "$1" "找不到 uv"; return; }
  local req out
  req="$(mktemp)"
  if ! (cd apps/api && uv export --frozen --all-groups --no-emit-project --no-emit-package jb-one-llm \
      --no-emit-package jb-one-agents --no-emit-package jb-one-worker --format requirements-txt -o "$req" >/dev/null 2>&1); then
    rm -f "$req"
    record 失敗 "$1" "uv export 失敗"
    return
  fi
  if out="$(uvx "pip-audit==${PIP_AUDIT_VERSION}" --strict --require-hashes --disable-pip -r "$req" 2>&1)"; then
    record 通過 "$1" "pip-audit ${PIP_AUDIT_VERSION}：$(tail -n 1 <<<"$out")"
  else
    record 失敗 "$1" "pip-audit：$(grep -iE 'found|vulnerab|error' <<<"$out" | tail -n 3 | paste -sd' ' -)"
  fi
  rm -f "$req"
}

check_pnpm_audit() {
  command -v pnpm >/dev/null || { record 失敗 "$1" "找不到 pnpm"; return; }
  local out
  if out="$(pnpm audit --prod --audit-level high 2>&1)"; then
    record 通過 "$1" "沒有 high 以上的弱點（--prod，$(tail -n 1 <<<"$out")）"
  else
    record 失敗 "$1" "pnpm audit：$(grep -iE 'vulnerabilit|high|critical|error' <<<"$out" | tail -n 3 | paste -sd' ' -)"
  fi
}

# ---------------------------------------------------------------- 4. 指標與健康端點的暴露設定（靜態）
check_compose() {
  command -v docker >/dev/null || { record 失敗 "$1" "找不到 docker（需要 docker compose config）"; return; }
  command -v jq >/dev/null || { record 失敗 "$1" "找不到 jq"; return; }
  # check-compose.sh 需要 .env；沒有就暫時用 .env.example（CI 也是這樣做），結束後移除
  local created=0 out status=0 prod
  if [[ ! -f .env ]]; then cp .env.example .env; created=1; fi
  out="$(COMPOSE_PROFILES=monitoring ./scripts/check-compose.sh 2>&1)" || status=$?
  prod="$(docker compose -f docker-compose.yml -f docker-compose.prod.yml config --format json 2>/dev/null)" || prod=""
  ((created == 0)) || rm -f .env
  if ((status != 0)); then
    record 失敗 "$1" "check-compose.sh：$(tail -n 2 <<<"$out" | paste -sd' ' -)"
    return
  fi
  if [[ -z "$prod" ]]; then
    record 失敗 "$1" "無法轉譯 prod 組合（docker compose config 失敗）"
    return
  fi
  # prod 組合額外規則：假 Provider 關閉、APP_ENV=production、Cookie Secure、內部服務不發布 port
  local problems="" exposed
  [[ "$(jq -r '.services.api.environment.AI_FAKE_PROVIDER' <<<"$prod")" == "false" ]] || problems+="api 的 AI_FAKE_PROVIDER 不是 false；"
  [[ "$(jq -r '.services.worker.environment.AI_FAKE_PROVIDER' <<<"$prod")" == "false" ]] || problems+="worker 的 AI_FAKE_PROVIDER 不是 false；"
  [[ "$(jq -r '.services.api.environment.APP_ENV' <<<"$prod")" == "production" ]] || problems+="api 的 APP_ENV 不是 production；"
  [[ "$(jq -r '.services.api.environment.AUTH_COOKIE_SECURE' <<<"$prod")" == "true" ]] || problems+="AUTH_COOKIE_SECURE 不是 true；"
  exposed="$(jq -r '[.services | to_entries[] | select(.key == "prometheus" or .key == "alertmanager" or .key == "loki" or .key == "promtail" or .key == "postgres" or .key == "redis") | select((.value.ports // []) | length > 0) | .key] | join(",")' <<<"$prod")"
  [[ -z "$exposed" ]] || problems+="prod 組合對主機發布了 $exposed 的 port；"
  if [[ -n "$problems" ]]; then
    record 失敗 "$1" "$problems"
  else
    record 通過 "$1" "check-compose.sh 通過；prod 組合 AI_FAKE_PROVIDER=false、APP_ENV=production、Cookie Secure、內部服務未發布 port"
  fi
}

check_nginx() {
  local files=() path f
  for path in "${nginx_paths[@]}"; do
    if [[ -d "$path" ]]; then
      while IFS= read -r f; do files+=("$f"); done < <(find "$path" -type f \( -name '*.conf' -o -name '*.conf.template' -o -name '*.template' \) 2>/dev/null)
    elif [[ -f "$path" ]]; then
      files+=("$path")
    fi
  done
  if ((${#files[@]} == 0)); then
    record 略過 "$1" "找不到任何 Nginx 設定；上線前請以 --nginx-conf 指定正式設定"
    return
  fi
  local problems="" found
  for f in "${files[@]}"; do
    found="$(python3 - "$f" <<'PY'
import re
import sys

# 註解：行首或空白之後的 #（正規表示式裡的 [^#] 不算）
text = re.sub(r"(?m)(^|[ \t])#[^\n]*", r"\1", open(sys.argv[1], encoding="utf-8").read())
if "proxy_pass" not in text:
    sys.exit(0)
blocked = re.compile(r"\bdeny\s+all\b|\breturn\s+(403|404)\b")
locations = re.findall(r"location\s+([^{]*)\{([^}]*)\}", text)
# /metrics 必須明確擋掉；/health（含版本與環境名稱）若有 location 也必須擋掉
metrics_ok = any("/metrics" in head and blocked.search(body) for head, body in locations)
if not metrics_ok:
    print("沒有擋掉 /metrics 的 location（deny all 或 return 403/404）")
for head, body in locations:
    if re.search(r"/health(?!/)", head) and not blocked.search(body):
        print("對外公開了 /health（含版本與環境名稱，只應開放 /health/live）")


def blocks(text: str, start: int) -> int:
    """從 start（`{` 的位置）找到對應的 `}`。"""
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return i
    return len(text)


def servers(text: str) -> list[str]:
    found = []
    for match in re.finditer(r"\bserver\s*\{", text):
        end = blocks(text, match.end() - 1)
        found.append(text[match.end() : end])
    return found


def parse_locations(server: str) -> list[tuple[str, str, str]]:
    result = []
    for match in re.finditer(r"location\s+(=|\^~|~\*|~)?\s*([^\s{]+)\s*\{([^}]*)\}", server):
        result.append((match.group(1) or "", match.group(2), match.group(3)))
    return result


def choose(locations: list[tuple[str, str, str]], uri: str) -> tuple[str, str, str] | None:
    """照 Nginx 的規則選 location：完全相符 → 最長前綴（^~ 就停）→ 依序第一個 regex → 最長前綴。"""
    for loc in locations:
        if loc[0] == "=" and loc[1] == uri:
            return loc
    prefixes = [loc for loc in locations if loc[0] in ("", "^~") and uri.startswith(loc[1])]
    longest = max(prefixes, key=lambda loc: len(loc[1]), default=None)
    if longest is not None and longest[0] == "^~":
        return longest
    for loc in locations:
        if loc[0] in ("~", "~*"):
            flags = re.IGNORECASE if loc[0] == "~*" else 0
            if re.search(loc[1], uri, flags):
                return loc
    return longest


# 只給 compose 內部網路呼叫的端點（P5-e1 #139；清單見 infrastructure/nginx/README.md）：
# 在每個有 proxy_pass 的 server 裡，這些網址都不能落到會轉送的 location
internal = [
    "/metrics",
    "/health",
    "/health/ready",
    "/runtime/health/ready",
    "/runtime/internal/deployments",
    "/runtime/internal/apps/demo/test-data/reset",
    "/runtime/internal/users/00000000-0000-0000-0000-000000000000/inbox",
    "/runtime/internal/apps/demo/health",
    "/api/v1/ops/alerts/webhook",
    "/api/v1/automation/recipients/resolve",
    "/api/v1/automation/runs/report",
    "/api/v1/notifications/render",
    "/api/v1/notifications/send",
    "/api/v1/integrations/connections/00000000-0000-0000-0000-000000000000/resolve",
    "/api/v1/integrations/connections/00000000-0000-0000-0000-000000000000/invoke",
]
public = ["/health/live", "/runtime/health/live", "/api/v1/auth/login", "/runtime/prod/apps/demo/manifest"]
for server in servers(text):
    if "proxy_pass" not in server or not re.search(r"listen\s+[^;]*443", server):
        continue
    locs = parse_locations(server)
    for uri in internal:
        loc = choose(locs, uri)
        if loc is not None and "proxy_pass" in loc[2] and not blocked.search(loc[2]):
            print(f"內部端點 {uri} 會被轉送（location {loc[0]} {loc[1]}）")
    for uri in public:
        loc = choose(locs, uri)
        if loc is None or "proxy_pass" not in loc[2]:
            print(f"{uri} 沒有轉送（應該對外開放）")
    if "ticket=" not in text:
        print("access log 沒有遮蔽 ticket query string")
    if "limit_req " not in server:
        print("沒有任何 limit_req（runtime、登入與 refresh 要限流）")
PY
)"
    [[ -z "$found" ]] || problems+="${f}：${found//$'\n'/、}；"
  done
  if [[ -n "$problems" ]]; then
    record 失敗 "$1" "$problems"
  else
    record 通過 "$1" "檢查 ${#files[@]} 個 Nginx 設定檔：/metrics、/health 與內部端點都已擋，ticket 已遮蔽，有限流"
  fi
}

# ---------------------------------------------------------------- 5. 對已部署環境的實際探測（選用）
check_live() {
  if [[ -z "$base_url" ]]; then
    record 略過 "$1" "沒有指定 --base-url（SECURITY_RECHECK_BASE_URL）；對已部署的環境才有意義"
    return
  fi
  base_url="${base_url%/}"
  local problems="" code
  code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "$base_url/metrics")"
  [[ "$code" == "403" || "$code" == "404" ]] || problems+="未帶 token 的 /metrics 回 ${code}（應為 403／404）；"
  code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 -H 'Authorization: Bearer wrong-token-for-recheck' "$base_url/metrics")"
  [[ "$code" == "403" || "$code" == "404" ]] || problems+="錯誤 token 的 /metrics 回 ${code}（應為 403／404）；"
  code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "$base_url/health/live")"
  [[ "$code" == "200" ]] || problems+="/health/live 回 ${code}；"
  local body
  body="$(curl -s --max-time 10 "$base_url/health" || true)"
  if grep -Eq '"(version|environment)"' <<<"$body"; then
    problems+="未登入即可讀到 /health 的版本與環境名稱（反向代理應擋掉 /health，只開 /health/live）；"
  fi
  code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "$base_url/docs")"
  [[ "$code" == "404" ]] || problems+="/docs 回 ${code}（production 應為 404）；"
  if [[ -n "$problems" ]]; then
    record 失敗 "$1" "$problems"
  else
    record 通過 "$1" "${base_url}：/metrics 無 token 與錯誤 token 都被拒、/health 未洩漏版本、/docs 關閉"
  fi
}

echo "正式上線前資安複檢（$(date '+%F %T')）"
run_check permission-matrix "權限矩陣回歸測試" check_permission_matrix
run_check gitleaks "Secret 掃描（gitleaks，含完整 git 歷史）" check_gitleaks
run_check pip-audit "Python 相依套件弱點（pip-audit）" check_pip_audit
run_check pnpm-audit "前端相依套件弱點（pnpm audit）" check_pnpm_audit
run_check compose "Compose 暴露面（port、固定 tag、/metrics、假 Provider）" check_compose
run_check nginx "Nginx 暴露面（/metrics、/health、內部端點、ticket、限流）" check_nginx
run_check live "已部署環境探測（/metrics、/health、/docs）" check_live

pass=0 fail=0 skip=0
for r in "${results[@]}"; do
  case "${r%%|*}" in 通過) ((pass++)) ;; 失敗) ((fail++)) ;; *) ((skip++)) ;; esac
done

echo
echo "結果：通過 ${pass}、失敗 ${fail}、略過 $skip"
((skip == 0)) || echo "注意：略過的項目沒有被檢查，上線前請補齊（--strict 會把略過視為失敗）"
echo "人工項目（HTTPS、Cookie、Grafana 帳號、webhook 來源限制）見 docs/OPERATIONS.md「正式上線前資安複檢清單」"

if [[ -n "$report" ]]; then
  {
    echo "# 資安複檢結果（$(date '+%F %T')）"
    echo
    echo "| 結果 | 項目 | 說明 |"
    echo "|---|---|---|"
    for r in "${results[@]}"; do
      IFS='|' read -r status name detail <<<"$r"
      echo "| $status | $name | ${detail//|/／} |"
    done
    echo
    echo "通過 ${pass}、失敗 ${fail}、略過 $skip"
  } >"$report"
  echo "清單已寫入 $report"
fi

((fail == 0)) || exit 1
if ((strict == 1 && skip > 0)); then
  exit 1
fi
exit 0
