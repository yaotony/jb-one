import { expect, type Page } from "@playwright/test";

/** 測試帳號（CI 用 seed 建立的 System Admin；可用環境變數覆寫）。 */
export const ADMIN_EMAIL = process.env.E2E_ADMIN_EMAIL ?? "e2e-admin@example.com";
export const ADMIN_PASSWORD = process.env.E2E_ADMIN_PASSWORD ?? "E2e-admin-password-1";
export const API_URL = process.env.E2E_API_URL ?? "http://127.0.0.1:8000";

/** 走登入頁 UI 登入（不直接打 API）。登入成功後會離開 /login。 */
export async function login(page: Page, next?: string): Promise<void> {
  await page.goto(next ? `/login?next=${encodeURIComponent(next)}` : "/login");
  const form = page.getByRole("form", { name: "帳號密碼登入" });
  await form.getByLabel("員工編號或電子郵件").fill(ADMIN_EMAIL);
  await form.getByLabel("密碼").fill(ADMIN_PASSWORD);
  await form.getByRole("button", { name: "登入" }).click();
  await expect(page).not.toHaveURL(/\/login/);
}

/** 產生唯一專案名稱（帶時間戳與隨機尾碼），避免不同次執行互相干擾。 */
export function uniqueProjectName(prefix = "E2E 專案"): string {
  const stamp = new Date().toISOString().replace(/[-:T.Z]/g, "").slice(0, 14);
  const rand = Math.random().toString(36).slice(2, 6);
  return `${prefix} ${stamp}-${rand}`;
}

/** 走建立專案頁 UI 建立專案，回傳專案 id 與名稱（結束時已在專案詳情頁）。 */
export async function createProject(page: Page, name = uniqueProjectName()): Promise<{ id: string; name: string }> {
  await page.goto("/projects/new");
  const form = page.getByRole("form", { name: "建立專案" });
  await form.getByLabel("專案名稱").fill(name);
  await form.getByLabel("說明（選填）").fill("由 Playwright E2E 建立");
  await form.getByRole("button", { name: "建立專案" }).click();
  await page.waitForURL(/\/projects\/(?!new)[^/]+$/);
  const id = new URL(page.url()).pathname.split("/").pop() ?? "";
  return { id, name };
}
