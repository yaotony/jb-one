#!/usr/bin/env bash
# 內部 registry 還原演練（#159）：用 compose profile `restore-drill` 啟一個臨時 registry
# （restore-registry，不對主機開 port），把備份 volume 裡最近一次的 registry 備份解到臨時 volume
# （restore-registry-data），再逐一 HEAD `app_versions` 引用的 digest（備份當下寫進 manifest 的清單），
# 並確認 manifest 引用的 blob 都在。結束時刪除臨時 registry 與臨時 volume，**完全不碰正式的 registry**。
#
# 用法（repo 根目錄，需要 .env）：
#   bash ./infrastructure/deployment/restore-registry-drill.sh                 # 最近一次 registry 備份
#   bash ./infrastructure/deployment/restore-registry-drill.sh --file <檔名>   # 指定備份檔（備份 volume 裡的檔名）
# 正式環境：COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml" bash ./infrastructure/deployment/restore-registry-drill.sh
#
# 環境變數：
#   COMPOSE                   compose 指令（預設 docker compose，開發組合）
#   RESTORE_DRILL_REPORT_DIR  報告目錄（預設 restore-drill-reports）
# 結束碼：0 通過；1 有引用的 image 缺少；2 無法執行（找不到備份等）
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

read -r -a compose <<<"${COMPOSE:-docker compose}"
compose+=(--profile restore-drill)
report_dir="${RESTORE_DRILL_REPORT_DIR:-restore-drill-reports}"
report="$report_dir/restore-registry-drill-$(date -u +%Y%m%dT%H%M%SZ).md"
project="$("${compose[@]}" config --format json | jq -r .name)"

cleanup() {
  "${compose[@]}" rm --stop --force -v restore-registry >/dev/null 2>&1 || true
  docker volume rm -f "${project}_restore-registry-data" >/dev/null 2>&1 || true
}
trap cleanup EXIT

mkdir -p "$report_dir"
cleanup

echo "啟動臨時 registry、解開備份並比對 digest…" >&2
set +e
"${compose[@]}" run --rm -T restore-registry-drill python -m jb_one_worker.backups registry-drill "$@" | tee "$report"
status=${PIPESTATUS[0]}
set -e

echo "報告：${report}（結束碼 ${status}）" >&2
exit "$status"
