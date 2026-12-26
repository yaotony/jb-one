/** 後端 API 位址。NEXT_PUBLIC_* 在 build 時就會寫進前端，改了要重新 build。 */
export const API_URL = (process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8000").replace(/\/+$/, "");

/** 應用執行服務（apps/runtime）位址：應用執行畫面直接從瀏覽器呼叫它。build 時寫進前端。 */
export const RUNTIME_URL = (process.env.NEXT_PUBLIC_RUNTIME_URL ?? "http://127.0.0.1:8001").replace(/\/+$/, "");

/**
 * Grafana 對外網址（維運中心「系統監控」的指標連結，新分頁開啟）。優先用後端 `/ops/overview` 回的
 * `links.grafana`（`OPS_GRAFANA_URL`）；後端沒設定時才用這個 build 時變數。兩者都沒有就不顯示連結。
 */
export const GRAFANA_URL = (process.env.NEXT_PUBLIC_GRAFANA_URL ?? "").replace(/\/+$/, "") || null;
