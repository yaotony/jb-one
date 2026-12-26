# syntax=docker/dockerfile:1
# Docker Sandbox 的 Node base image（P4-c #51）：page 程式碼服務的建置與檢查都用它。
#   make sandbox-images        # tag：jb-one/sandbox-node:24.24-1（與 SANDBOX_NODE_IMAGE 一致）
#
# - 版本全部鎖死（Node、pnpm、預熱套件跟 apps/generator/code 的 page 模板一致）。
# - 建置與檢查都在 --network none 跑：先把 pnpm 本身（npm 快取）與常用套件（pnpm store）
#   下載好（npm 快取在 /opt/npm-cache、pnpm 快取與 store 在 /opt/xdg-*），再設
#   npm_config_offline=true，npm 與 pnpm 都只用快取。要加套件就改 sandbox-node/package.json、改 tag 重建，並同步 .env 的 SANDBOX_NODE_IMAGE。
# - 模板 Dockerfile 以 build arg 把 NODE_IMAGE 換成這個 image（它會再 `npm install -g pnpm`，
#   離線時從 npm 快取安裝同一個版本）。
# - 不建立使用者：模板的 runtime stage 會自己建 uid 10001 的 app；檢查容器以 --user 10001:10001 執行。

ARG NODE_IMAGE=node:24.24-alpine3.25
FROM ${NODE_IMAGE}
ARG PNPM_VERSION=10.15.0
# pnpm 的 metadata 快取（XDG_CACHE_HOME/pnpm）與 store（XDG_DATA_HOME/pnpm/store）固定在 /opt：
# 檢查容器以 uid 10001、HOME=/tmp 執行，放在 ~ 底下會找不到預熱的快取
ENV npm_config_cache=/opt/npm-cache \
    XDG_CACHE_HOME=/opt/xdg-cache \
    XDG_DATA_HOME=/opt/xdg-data \
    NEXT_TELEMETRY_DISABLED=1
# store 是 root 擁有：檢查容器（uid 10001）安裝時改用複製，不用 hardlink（hardlink 不能 chmod）
ENV npm_config_package_import_method=copy

RUN npm install -g pnpm@${PNPM_VERSION}

WORKDIR /opt/sandbox-warmup
COPY sandbox-node/package.json ./
RUN pnpm install \
    && rm -rf node_modules \
    && chmod -R a+rwX /opt/npm-cache /opt/xdg-cache /opt/xdg-data /opt/sandbox-warmup

ENV npm_config_offline=true
WORKDIR /
