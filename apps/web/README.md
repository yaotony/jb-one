# apps/web

Next.js 16（App Router）＋ React 19 ＋ TypeScript strict ＋ Tailwind CSS 4 ＋ shadcn/ui 風格元件的平台前端（yaotony/jb-one#4）。

## 路由

| 路由 | 內容 |
|---|---|
| `/` | 首頁 |
| `/login` | 帳密登入表單與 Microsoft 登入按鈕；`/login/callback` 是 SSO 完成後取得 token 的中繼頁 |
| `/dashboard` | 後端健康狀態卡片（呼叫 `/health/ready`，含 loading、503、網路錯誤） |
| `/projects` | 空狀態 |
| `/settings` | 空狀態＋「設計系統」元件範例（示意資料） |

## 目錄

```
app/                  路由與 layout
components/layout/    側欄、頂欄、AppShell
components/ui/        按鈕、pill、stamp、.copy 區域、工單 order、loading／error／empty、表單欄位
components/health/    Dashboard 的健康狀態卡片
components/design/    設計系統範例（/settings 下）
lib/api-client.ts     以 @jb-one/shared-types 包裝 fetch，統一處理 {success, data}／{success:false, error}
app/globals.css       design tokens（淺／深兩套 CSS 變數）與 .pill／.stamp／.copy／.order
```

視覺規則見根目錄 `DESIGN.md`。顏色一律用 token（`bg-paper`、`text-ink-2`、`border-rule` …），不寫死色碼。

## 指令

在 repo 根目錄執行（pnpm workspace）：

```bash
pnpm install --frozen-lockfile
pnpm --filter @jb-one/web dev     # http://localhost:3000
pnpm lint && pnpm typecheck && pnpm test && pnpm build
```

## 環境變數

| 變數 | 預設 | 說明 |
|---|---|---|
| `NEXT_PUBLIC_API_URL` | `http://127.0.0.1:8000` | 瀏覽器連後端的位址。build 時寫進前端，改了要重新 build |
| `NEXT_PUBLIC_GRAFANA_URL` | 空 | 維運中心「系統監控」的 Grafana 連結備援網址。平常由後端 `OPS_GRAFANA_URL`（`/ops/overview` 的 `links.grafana`）提供，後端沒設定時才用這個；兩者都沒有就不顯示連結 |

瀏覽器直接呼叫後端，所以後端必須允許前端來源的 CORS。

## 維運中心（P7-d，#56）

側欄「維運中心」群組：系統監控 `/ops/monitoring`（`ops.overview.read`）、異常紀錄 `/ops/incidents`（`ops.incidents.read`，詳情 `/ops/incidents/{id}`）、告警規則 `/ops/rules`（`ops.rules.manage`；只有 `ops.incidents.read` 的人直接開網址是唯讀）。處置動作（確認、轉人工、解決、誤報、指派、備註）需要 `ops.incidents.manage`，按鈕依後端回的 `allowed_transitions` 出現。異常列表與詳情用 SSE 即時更新：`POST /ops/events/ticket` 換一次性 ticket 連 `/ops/incidents/events`，斷線時換新 ticket、帶 `last_event_id` 以指數退避重連（`lib/ops-api.ts` 的 `subscribeIncidentEvents`）。Dashboard 的「未關閉異常」來自 `GET /dashboard/summary` 的 `open_incidents`，0 筆顯示「無異常」。

## 維運報告（#59）

`/ops/reports`（`components/ops/reports-page.tsx`）：報告列表、線上閱讀（react-markdown，沿用文件預覽的渲染方式）、下載 PDF（帶 Bearer 取回 blob，不能用 `<a href>`）、手動產生（有 `ops.reports.manage` 才顯示）。側欄與分頁籤依 `ops.reports.read` 顯示。測試：`test/ops-reports.test.tsx`。
