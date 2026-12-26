import { expect, test } from "@playwright/test";
import { createProject, login, uniqueProjectName } from "./fixtures";

test.describe("工作區產生需求文件並停在確認閘門", () => {
  test.describe.configure({ mode: "serial" });

  test("送出一句話需求後任務停在「需求文件待確認」並產出文件", async ({ page }) => {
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

    // CI 沒有 runtime 服務，不會真的生成應用：需求分析完成後任務停在確認文件閘門（waiting_user）。
    // 若變「失敗」立即讓測試失敗並印出面板文字
    await expect
      .poll(
        async () => {
          const status = await task.getAttribute("data-status");
          if (status === "failed" || status === "cancelled") {
            throw new Error(`任務結束於 ${status}，進度面板內容：\n${await progress.innerText()}`);
          }
          return status;
        },
        { timeout: 90_000, intervals: [1_000, 2_000, 3_000], message: "等待任務停在需求文件待確認" },
      )
      .toBe("waiting_user");

    // 看得到「需求文件待確認」區塊；文件還沒確認，「開始生成應用」停用並用文字說明原因
    const gate = progress.getByTestId("generation-gate");
    await expect(gate.getByRole("heading", { name: "需求文件待確認" })).toBeVisible();
    await expect(gate.getByRole("button", { name: "開始生成應用" })).toBeDisabled();
    await expect(gate.getByTestId("gate-reasons")).toContainText("請先確認");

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
