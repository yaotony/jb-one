#!/bin/sh
# compose 的一次性服務 `n8n-nodes-build` 執行（n8n-import、n8n 啟動前）：build 平台節點套件
# n8n-nodes-jb-one（integrations/n8n/nodes），安裝到 n8n 的社群節點目錄
# ~/.n8n/nodes/node_modules/n8n-nodes-jb-one（n8n-data volume）。
#
# 為什麼不用 N8N_CUSTOM_EXTENSIONS：n8n 1.x 從自訂目錄載入的節點型別一律是 `CUSTOM.<name>`，
# 和平台白名單的 `n8n-nodes-jb-one.<name>` 對不上；社群節點目錄才會用 package.json 的 name 當前綴。
# 套件執行期零相依（只用 Node 內建 crypto 與 n8n 傳入的 helpers），所以只複製 package.json 與 dist。
#
# 冪等：每次 up 都重新 build 並覆蓋；npm ci 需要能連 npm registry（devDependencies：typescript、
# n8n-workflow 型別）。離線環境請先在有網路的機器 build，再把 dist 放進 volume（見 README）。
set -eu

src=/src
target="${HOME}/.n8n/nodes/node_modules/n8n-nodes-jb-one"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

# 唯讀掛載的原始碼複製到暫存目錄（不帶本機的 node_modules、dist）
tar -C "$src" --exclude=./node_modules --exclude=./dist -cf - . | tar -C "$work" -xf -
cd "$work"
# n8n image 設了 NODE_ENV=production，npm ci 預設會略過 devDependencies（找不到 tsc，#163）
npm ci --include=dev --no-audit --no-fund
npm run build

mkdir -p "$(dirname "$target")"
rm -rf "$target.tmp"
mkdir -p "$target.tmp"
cp package.json "$target.tmp/"
cp -R dist "$target.tmp/dist"
rm -rf "$target"
mv "$target.tmp" "$target"
echo "已安裝 n8n-nodes-jb-one 到 $target"
