import { expect, test } from "@playwright/test";
import { ADMIN_EMAIL, ADMIN_PASSWORD } from "./fixtures";

test.describe("登入", () => {
  test.describe.configure({ mode: "serial" });

  test("未登入開受保護頁會導到 /login 並帶 next", async ({ page }) => {
    await page.goto("/projects");
    await expect(page).toHaveURL(/\/login\?next=%2Fprojects/);
  });

  test("錯誤密碼顯示錯誤訊息且停留在登入頁", async ({ page }) => {
    await page.goto("/login");
    const form = page.getByRole("form", { name: "帳號密碼登入" });
    await form.getByLabel("員工編號或電子郵件").fill(ADMIN_EMAIL);
    await form.getByLabel("密碼").fill("definitely-wrong-password");
    await form.getByRole("button", { name: "登入" }).click();
    // 錯誤以 ErrorState 呈現；訊息內容由後端決定，只斷言有出現錯誤且沒離開登入頁
    // Next 的 route announcer 也是 role=alert（內容常為空），所以只取有文字的那個
    await expect(page.getByRole("alert").filter({ hasText: /\S/ })).toBeVisible();
    await expect(page).toHaveURL(/\/login/);
  });

  test("正確密碼登入後進到 /dashboard", async ({ page }) => {
    await page.goto("/login");
    const form = page.getByRole("form", { name: "帳號密碼登入" });
    await form.getByLabel("員工編號或電子郵件").fill(ADMIN_EMAIL);
    await form.getByLabel("密碼").fill(ADMIN_PASSWORD);
    await form.getByRole("button", { name: "登入" }).click();
    await expect(page).toHaveURL(/\/dashboard/);
  });

  test("帶 next 登入後回到 next 頁面", async ({ page }) => {
    await page.goto("/login?next=%2Fprojects");
    const form = page.getByRole("form", { name: "帳號密碼登入" });
    await form.getByLabel("員工編號或電子郵件").fill(ADMIN_EMAIL);
    await form.getByLabel("密碼").fill(ADMIN_PASSWORD);
    await form.getByRole("button", { name: "登入" }).click();
    await expect(page).toHaveURL(/\/projects$/);
  });
});
