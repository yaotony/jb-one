#!/bin/sh
# compose 的一次性服務 `n8n-import` 執行（n8n 啟動前）：匯入 workflows/ 下的平台範例流程並啟用。
# 冪等：同一個 workflow id 重複匯入會覆寫（平台是流程定義的唯一真實來源，在 n8n 介面改的會被蓋掉）。
#
# 驗章用的 secret 在匯入時套進流程（n8n 關閉了 Code 節點讀環境變數，n8n 主容器也沒有這個變數）；
# repo 裡的 JSON 只有佔位字串 __JB_ONE_WEBHOOK_SECRET__。換 secret 後重新 up 就會重新套入。
set -eu

: "${JB_ONE_WEBHOOK_SECRET:?缺少 JB_ONE_WEBHOOK_SECRET}"
case "$JB_ONE_WEBHOOK_SECRET" in
  *[!A-Za-z0-9_-]*) echo "JB_ONE_WEBHOOK_SECRET 只能用英數字與 - _" >&2; exit 1 ;;
esac
if [ "${#JB_ONE_WEBHOOK_SECRET}" -lt 32 ]; then
  echo "JB_ONE_WEBHOOK_SECRET 長度至少 32 字元" >&2
  exit 1
fi

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

for file in /seed/workflows/*.json; do
  target="$work/$(basename "$file")"
  node -e '
    const fs = require("fs");
    const [src, dst] = process.argv.slice(1);
    const text = fs.readFileSync(src, "utf8");
    fs.writeFileSync(dst, text.split("__JB_ONE_WEBHOOK_SECRET__").join(process.env.JB_ONE_WEBHOOK_SECRET), { mode: 0o600 });
  ' "$file" "$target"
  echo "匯入 $file"
  n8n import:workflow --input="$target"
done

# 平台事件接收流程（驗章範例）：啟用後 webhook 才會註冊在 /webhook/jb-one-events
n8n update:workflow --id=jbOneEventRecv01 --active=true
