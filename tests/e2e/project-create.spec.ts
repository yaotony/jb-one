import { expect, test } from "@playwright/test";
import { createProject, login, uniqueProjectName } from "./fixtures";

test.describe("建立專案", () => {
  test.describe.configure({ mode: "serial" });

  test("建立後導到詳情頁且名稱正確", async ({ page }) => {
    await login(page);
    const name = uniqueProjectName("E2E 建立");
    const project = await createProject(page, name);
    await expect(page).toHaveURL(new RegExp(`/projects/${project.id}$`));
    await expect(page.getByRole("heading", { name })).toBeVisible();
    await expect(page.getByRole("link", { name: "開啟 AI 開發工作區" })).toBeVisible();
  });
});
