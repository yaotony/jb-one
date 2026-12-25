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

瀏覽器直接呼叫後端，所以後端必須允許前端來源的 CORS。
