import { expect, test } from "@playwright/test";
import { createProject, login, uniqueProjectName } from "./fixtures";

test.describe("工作區產生需求文件", () => {
  test.describe.configure({ mode: "serial" });

  test("送出一句話需求後任務完成並產出文件", async ({ page }) => {
    // 含 AI 任務等待時間（demo Provider 應很快，但保留餘裕）
    test.setTimeout(180_000);

    await login(page);
    const { id } = await createProject(page, uniqueProjectName("E2E 工作區"));

    await page.getByRole("link", { name: "開啟 AI 開發工作區" }).click();
    await expect(page).toHaveURL(new RegExp(`/projects/${id}/workspace$`));

    // 新增對話
    await page.getByRole("button", { name: "新增對話" }).click();
    const createForm = page.getByRole("form", { name: "新增對話" });
    await createForm.getByPlaceholder("例如：請假流程需求").fill("設備管理需求");
    await createForm.getByRole("button", { name: "建立" }).click();
    await expect(page.getByRole("list", { name: "對話列表" }).getByText("設備管理需求")).toBeVisible();

    // 送出一句話需求（Enter 送出）
    const composer = page.getByPlaceholder(/^描述你的需求/);
    await composer.fill("建立設備管理系統");
    await composer.press("Enter");

    // 進度面板出現任務
    const progress = page.getByTestId("workspace-progress");
    const task = progress.getByTestId("task-progress");
    await expect(task).toBeVisible({ timeout: 30_000 });

    // 狀態最後變成「已完成」；若變「失敗」立即讓測試失敗並印出面板文字
    await expect
      .poll(
        async () => {
          const status = await task.getAttribute("data-status");
          if (status === "failed" || status === "cancelled") {
            throw new Error(`任務結束於 ${status}，進度面板內容：\n${await progress.innerText()}`);
          }
          return status;
        },
        { timeout: 90_000, intervals: [1_000, 2_000, 3_000], message: "等待任務狀態變成已完成" },
      )
      .toBe("succeeded");
    await expect(task.getByText("已完成", { exact: true }).first()).toBeVisible();

    // 文件列表至少一份
    const docs = progress.getByRole("list", { name: "產出文件清單" }).getByRole("listitem");
    await expect(docs.first()).toBeVisible();
    expect(await docs.count()).toBeGreaterThanOrEqual(1);

    // 開啟第一份文件，預覽應有內容
    await docs.first().getByRole("button").click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByTestId("doc-status")).toBeVisible();
    await expect(dialog.getByTestId("markdown-preview")).toBeVisible();
  });
});
