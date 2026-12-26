import { expect, test } from "@playwright/test";
import { createProject, login, uniqueProjectName } from "./fixtures";

/*
 * 情境 4「列表頁」。
 * 應用程式中心（Phase 3）還沒有，先用 /projects 專案列表頁代替：斷言剛建立的專案名稱出現在列表。
 * TODO(Phase 3)：應用程式中心上線後，改成建立應用程式並斷言它出現在應用程式中心列表。
 */
test.describe("列表頁", () => {
  test.describe.configure({ mode: "serial" });

  test("專案列表顯示剛建立的專案", async ({ page }) => {
    await login(page);
    const { name, id } = await createProject(page, uniqueProjectName("E2E 列表"));
    await page.goto("/projects");
    const link = page.getByRole("link", { name });
    await expect(link).toBeVisible();
    await expect(link).toHaveAttribute("href", `/projects/${id}`);
  });
});
