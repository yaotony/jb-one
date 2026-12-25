#!/usr/bin/env bash
# 還原演練（#46）：用 compose profile `restore-drill` 啟一個臨時 PostgreSQL（restore-db），
# 把備份 volume 裡最近一次的平台資料庫備份還原進去，比對資料表數與每表筆數（基準是備份當下
# 寫的 manifest），輸出 Markdown 報告。結束時刪除臨時資料庫與它的 volume。
#
# 用法（repo 根目錄，需要 .env）：
#   ./infrastructure/deployment/restore-drill.sh                 # 最近一次備份
#   ./infrastructure/deployment/restore-drill.sh --file <檔名>   # 指定備份檔（備份 volume 裡的檔名）
# 正式環境：COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml" ./infrastructure/deployment/restore-drill.sh
#
# 環境變數：
#   COMPOSE                   compose 指令（預設 docker compose，開發組合）
#   RESTORE_DRILL_REPORT_DIR  報告目錄（預設 restore-drill-reports）
# 結束碼：0 全部一致；1 有資料表或筆數不一致；2 無法執行（找不到備份、還原失敗等）
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

read -r -a compose <<<"${COMPOSE:-docker compose}"
compose+=(--profile restore-drill)
report_dir="${RESTORE_DRILL_REPORT_DIR:-restore-drill-reports}"
report="$report_dir/restore-drill-$(date -u +%Y%m%dT%H%M%SZ).md"

cleanup() {
  # -v：連同 restore-db 的匿名 volume 一起刪，不留還原出來的資料
  "${compose[@]}" rm --stop --force -v restore-db >/dev/null 2>&1 || true
}
trap cleanup EXIT

mkdir -p "$report_dir"
echo "啟動臨時 PostgreSQL（restore-db）…" >&2
cleanup
"${compose[@]}" up -d --wait restore-db

echo "還原並比對…" >&2
set +e
"${compose[@]}" run --rm --no-deps -T restore-drill python -m jb_one_worker.backups drill "$@" | tee "$report"
status=${PIPESTATUS[0]}
set -e

echo "報告：${report}（結束碼 ${status}）" >&2
exit "$status"
