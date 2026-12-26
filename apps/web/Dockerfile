# syntax=docker/dockerfile:1
# 平台前端 image。build context 是 repo 根目錄（pnpm workspace 需要根檔與 packages/shared-types）：
#   docker build -f apps/web/Dockerfile --build-arg NEXT_PUBLIC_API_URL=http://127.0.0.1:8000 \
#     --build-arg NEXT_PUBLIC_SSO_ENABLED=false .
# 以非 root 使用者執行（uid 10001）；不需要也不應掛載 Docker socket。

ARG NODE_IMAGE=node:24.24-alpine3.25
ARG PNPM_VERSION=10.15.0

# ---- 安裝相依套件（只依 lockfile） ----
FROM ${NODE_IMAGE} AS deps
ARG PNPM_VERSION
RUN npm install -g pnpm@${PNPM_VERSION}
WORKDIR /repo
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
COPY apps/web/package.json apps/web/package.json
COPY packages/shared-types/package.json packages/shared-types/package.json
RUN --mount=type=cache,target=/root/.local/share/pnpm/store \
    pnpm install --frozen-lockfile

# ---- 建置（standalone output） ----
FROM deps AS builder
# NEXT_PUBLIC_* 會在 build 時寫進前端程式碼：填「瀏覽器」連得到的後端位址
ARG NEXT_PUBLIC_API_URL=http://127.0.0.1:8000
# 應用執行服務（apps/runtime）位址，瀏覽器直接呼叫它；正式環境由反向代理對外（要擋 /runtime/internal/*）
ARG NEXT_PUBLIC_RUNTIME_URL=http://127.0.0.1:8001
# 只有 "true" 才顯示可用的「使用 Microsoft 登入」按鈕，要與 api 的 SSO_ENABLED 一致
ARG NEXT_PUBLIC_SSO_ENABLED=false
ENV NEXT_PUBLIC_API_URL=${NEXT_PUBLIC_API_URL} \
    NEXT_PUBLIC_RUNTIME_URL=${NEXT_PUBLIC_RUNTIME_URL} \
    NEXT_PUBLIC_SSO_ENABLED=${NEXT_PUBLIC_SSO_ENABLED} \
    NEXT_TELEMETRY_DISABLED=1
COPY apps/web apps/web
COPY packages/shared-types packages/shared-types
RUN pnpm --filter @jb-one/web build

# ---- 執行環境 ----
FROM ${NODE_IMAGE} AS runtime
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    HOSTNAME=0.0.0.0 \
    PORT=3000

RUN addgroup -S -g 10001 app && adduser -S -u 10001 -G app -h /app -s /sbin/nologin app

WORKDIR /app
# standalone 在 monorepo 中會保留 apps/web 目錄結構，server.js 在 apps/web/server.js
COPY --from=builder --chown=app:app /repo/apps/web/.next/standalone ./
COPY --from=builder --chown=app:app /repo/apps/web/.next/static ./apps/web/.next/static

USER app
EXPOSE 3000

HEALTHCHECK --interval=15s --timeout=3s --start-period=15s --retries=3 \
    CMD ["node", "-e", "fetch('http://127.0.0.1:3000/').then((r) => process.exit(r.ok ? 0 : 1)).catch(() => process.exit(1))"]

CMD ["node", "apps/web/server.js"]
