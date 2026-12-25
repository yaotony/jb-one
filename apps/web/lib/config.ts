/** 後端 API 位址。NEXT_PUBLIC_* 在 build 時就會寫進前端，改了要重新 build。 */
export const API_URL = (process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8000").replace(/\/+$/, "");
