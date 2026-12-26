#!/usr/bin/env bash
# 壓力測試入口（#50）：跑 k6、同時取樣容器資源，結束後產出 Markdown 報告。
# 一般用 `make loadtest`；參數全部用環境變數（預設值與說明見 docs/OPERATIONS.md「效能測試」）。
#
#   LOADTEST_VUS=100 LOADTEST_DURATION=10m \
#   LOADTEST_ADMIN_IDENTIFIER=admin LOADTEST_ADMIN_PASSWORD=... make loadtest
#
# 結束碼：0 全部達標；1 有項目不達標（含規模未達 100 人）；2 前置檢查或 k6 本身失敗。
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."
root="$(pwd)"

: "${LOADTEST_VUS:=20}"
: "${LOADTEST_DURATION:=2m}"
: "${LOADTEST_RAMP_UP:=10s}"
: "${LOADTEST_AI_TASKS:=10}"
: "${LOADTEST_AI_ROUNDS:=2}"
: "${LOADTEST_SSE_HOLD_SECONDS:=30}"
: "${LOADTEST_BASE_URL:=http://127.0.0.1:${API_HOST_PORT:-8000}}"
: "${LOADTEST_WEB_URL:=http://127.0.0.1:${WEB_HOST_PORT:-3000}}"
: "${LOADTEST_COMPOSE_PROJECT:=jb-one-loadtest}"
: "${LOADTEST_STATS_INTERVAL:=5}"
: "${LOADTEST_K6:=auto}" # auto｜local｜docker
: "${LOADTEST_K6_IMAGE:=grafana/k6:2.4.0}"
: "${LOADTEST_RUN_ID:=$(date +%m%d%H%M%S)}"
: "${LOADTEST_OUTPUT_DIR:=${root}/loadtest-results/${LOADTEST_RUN_ID}}"
: "${LOADTEST_ADMIN_IDENTIFIER:=}"
: "${LOADTEST_ADMIN_PASSWORD:=}"

die() {
  echo "loadtest：$*" >&2
  exit 2
}

[[ -n "$LOADTEST_ADMIN_IDENTIFIER" && -n "$LOADTEST_ADMIN_PASSWORD" ]] \
  || die "需要設定 LOADTEST_ADMIN_IDENTIFIER 與 LOADTEST_ADMIN_PASSWORD（用來建立測試帳號，會在結束時停用）"
[[ "$LOADTEST_VUS" =~ ^[0-9]+$ && "$LOADTEST_VUS" -ge 1 ]] || die "LOADTEST_VUS 必須是正整數"
command -v curl >/dev/null || die "需要 curl"
command -v python3 >/dev/null || die "需要 python3（產生報告）"

curl -fsS --max-time 5 "${LOADTEST_BASE_URL}/health/ready" >/dev/null \
  || die "連不到 ${LOADTEST_BASE_URL}/health/ready；請先啟動環境（本機：make loadtest-up）"

mkdir -p "$LOADTEST_OUTPUT_DIR"
echo "輸出目錄：${LOADTEST_OUTPUT_DIR}"

host_load() { uptime | sed -e 's/.*load averages*: *//' -e 's/,//g'; }
load_start="$(host_load)"

# ---- 容器資源取樣（只針對本機 compose 專案；取不到就略過） ----
stats_file="${LOADTEST_OUTPUT_DIR}/docker-stats.jsonl"
: >"$stats_file"
sampler_pid=""
sample_stats() {
  while true; do
    names=()
    while IFS= read -r name; do
      [[ -z "$name" ]] || names+=("$name")
    done < <(docker ps --filter "label=com.docker.compose.project=${LOADTEST_COMPOSE_PROJECT}" --format '{{.Names}}' 2>/dev/null || true)
    if ((${#names[@]} > 0)); then
      docker stats --no-stream --format '{{json .}}' "${names[@]}" 2>/dev/null \
        | sed "s/^{/{\"Project\":\"${LOADTEST_COMPOSE_PROJECT}\",\"At\":\"$(date -u +%FT%TZ)\",/" >>"$stats_file" || true
    fi
    sleep "$LOADTEST_STATS_INTERVAL"
  done
}
if command -v docker >/dev/null 2>&1; then
  sample_stats &
  sampler_pid=$!
fi
cleanup() {
  if [[ -n "$sampler_pid" ]]; then
    kill "$sampler_pid" 2>/dev/null || true
    wait "$sampler_pid" 2>/dev/null || true
  fi
}
trap cleanup EXIT

# ---- k6 ----
summary_host="${LOADTEST_OUTPUT_DIR}/summary.json"
k6_env=(
  LOADTEST_VUS LOADTEST_DURATION LOADTEST_RAMP_UP LOADTEST_AI_TASKS LOADTEST_AI_ROUNDS
  LOADTEST_SSE_HOLD_SECONDS LOADTEST_RUN_ID LOADTEST_ADMIN_IDENTIFIER LOADTEST_ADMIN_PASSWORD
  LOADTEST_AI_TIMEOUT_SECONDS LOADTEST_THINK_MIN_SECONDS LOADTEST_THINK_MAX_SECONDS
  LOADTEST_USER_PASSWORD LOADTEST_API_P95_MS LOADTEST_PAGE_P95_MS LOADTEST_WARMUP
  LOADTEST_MAX_FAILURE_LOGS
)

use_docker=0
case "$LOADTEST_K6" in
  local) command -v k6 >/dev/null || die "LOADTEST_K6=local 但找不到 k6" ;;
  docker) use_docker=1 ;;
  auto) command -v k6 >/dev/null || use_docker=1 ;;
  *) die "LOADTEST_K6 只能是 auto、local、docker" ;;
esac

k6_status=0
if ((use_docker)); then
  command -v docker >/dev/null || die "找不到 k6，也沒有 docker 可以用 ${LOADTEST_K6_IMAGE}"
  docker_args=(
    run --rm -i
    -v "${root}/scripts/loadtest:/scripts:ro" -v "${LOADTEST_OUTPUT_DIR}:/results"
    -e "LOADTEST_SUMMARY_FILE=/results/summary.json"
  )
  if [[ "$(uname -s)" == "Linux" ]]; then
    # Linux：與主機共用網路，127.0.0.1 就是主機（只綁 127.0.0.1 的 port 也連得到）
    docker_args+=(--network host -e "LOADTEST_BASE_URL=${LOADTEST_BASE_URL}" -e "LOADTEST_WEB_URL=${LOADTEST_WEB_URL}")
  else
    # Docker Desktop（macOS、Windows）：容器內的 127.0.0.1 不是主機，改指向 host.docker.internal
    to_container_url() { sed -e 's#//127\.0\.0\.1#//host.docker.internal#' -e 's#//localhost#//host.docker.internal#' <<<"$1"; }
    docker_args+=(
      -e "LOADTEST_BASE_URL=$(to_container_url "$LOADTEST_BASE_URL")"
      -e "LOADTEST_WEB_URL=$(to_container_url "$LOADTEST_WEB_URL")"
    )
  fi
  for name in "${k6_env[@]}"; do
    [[ -z "${!name:-}" ]] || docker_args+=(-e "${name}=${!name}")
  done
  docker "${docker_args[@]}" "$LOADTEST_K6_IMAGE" run /scripts/loadtest.js || k6_status=$?
else
  export LOADTEST_BASE_URL LOADTEST_WEB_URL
  LOADTEST_SUMMARY_FILE="$summary_host" k6 run "${root}/scripts/loadtest/loadtest.js" || k6_status=$?
fi

cleanup
sampler_pid=""

# k6 結束碼 99＝閾值沒過（報告會再判一次）；其他非 0 是腳本或環境問題
if [[ ! -s "$summary_host" ]]; then
  die "k6 沒有產生摘要（結束碼 ${k6_status}），看上面的輸出"
fi
if ((k6_status != 0 && k6_status != 99)); then
  die "k6 異常結束（結束碼 ${k6_status}）"
fi

load_end="$(host_load)"
report_status=0
python3 "${root}/scripts/loadtest/report.py" --summary "$summary_host" --stats "$stats_file" \
  --host-load "開始 ${load_start}；結束 ${load_end}" --out "${LOADTEST_OUTPUT_DIR}/report.md" >/dev/null || report_status=$?
cat "${LOADTEST_OUTPUT_DIR}/report.md"
echo
echo "報告：${LOADTEST_OUTPUT_DIR}/report.md"
exit "$report_status"
