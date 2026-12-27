#!/usr/bin/env bash
# Gitea 還原演練（P7-h #60）：用 compose profile `restore-drill` 把備份 volume 裡最近一次的 Gitea 備份
# 解到兩個臨時 volume（restore-gitea-data／restore-gitea-config），比對 repo 數與 SQLite 的 repository
# 筆數（基準是備份當下寫的 manifest），再用這兩個 volume 啟一個臨時 Gitea（restore-gitea，不對主機開
# port）確認它開得起來、讀得到使用者。結束時刪除臨時 Gitea 與兩個臨時 volume，**完全不碰正式的 Gitea**。
#
# 用法（repo 根目錄，需要 .env）：
#   ./infrastructure/deployment/restore-gitea-drill.sh                 # 最近一次 Gitea 備份
#   ./infrastructure/deployment/restore-gitea-drill.sh --file <檔名>   # 指定備份檔（備份 volume 裡的檔名）
# 正式環境：COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml" ./infrastructure/deployment/restore-gitea-drill.sh
#
# 環境變數：
#   COMPOSE                   compose 指令（預設 docker compose，開發組合）
#   RESTORE_DRILL_REPORT_DIR  報告目錄（預設 restore-drill-reports）
# 結束碼：0 通過；1 repo 數或筆數不一致、或臨時 Gitea 起不來；2 無法執行（找不到備份等）
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

read -r -a compose <<<"${COMPOSE:-docker compose}"
compose+=(--profile restore-drill)
report_dir="${RESTORE_DRILL_REPORT_DIR:-restore-drill-reports}"
report="$report_dir/restore-gitea-drill-$(date -u +%Y%m%dT%H%M%SZ).md"
project="$("${compose[@]}" config --format json | jq -r .name)"

cleanup() {
  "${compose[@]}" rm --stop --force -v restore-gitea >/dev/null 2>&1 || true
  docker volume rm -f "${project}_restore-gitea-data" "${project}_restore-gitea-config" >/dev/null 2>&1 || true
}
trap cleanup EXIT

mkdir -p "$report_dir"
cleanup
echo "建立空的臨時 volume（擁有者是 Gitea rootless 的 uid 1000）…" >&2
"${compose[@]}" run --rm --no-deps --entrypoint true restore-gitea

echo "解開 Gitea 備份並比對…" >&2
set +e
"${compose[@]}" run --rm --no-deps -T restore-gitea-drill python -m jb_one_worker.backups gitea-drill "$@" | tee "$report"
status=${PIPESTATUS[0]}
set -e
if [[ "$status" != 0 ]]; then
  echo "報告：${report}（結束碼 ${status}）" >&2
  exit "$status"
fi

echo "用還原出來的資料啟動臨時 Gitea…" >&2
started=$(date +%s)
if "${compose[@]}" up -d --no-deps --wait --wait-timeout 180 restore-gitea >/dev/null; then
  elapsed=$(($(date +%s) - started))
  users="$("${compose[@]}" exec -T restore-gitea gitea admin user list 2>/dev/null | tail -n +2 | grep -c . || true)"
  {
    echo "- 臨時 Gitea：啟動成功（${elapsed} 秒，健康檢查 /api/healthz 通過）"
    echo "- 臨時 Gitea 讀到的使用者數：${users}"
  } | tee -a "$report"
else
  echo "- 臨時 Gitea：**啟動失敗**（3 分鐘內健康檢查沒有通過），請看 \`${compose[*]} logs restore-gitea\`" | tee -a "$report"
  "${compose[@]}" logs --tail 50 restore-gitea >&2 || true
  status=1
fi

echo "報告：${report}（結束碼 ${status}）" >&2
exit "$status"
