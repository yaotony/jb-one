import { defineConfig, devices } from "@playwright/test";

const isCI = Boolean(process.env.CI);

/**
 * 跨服務 E2E。服務由外部啟動（CI 或本機 compose），這裡只負責連線：
 * - E2E_BASE_URL：web，預設 http://127.0.0.1:3000
 * - E2E_API_URL：api，預設 http://127.0.0.1:8000（目前 spec 只走 UI，保留給需要時使用）
 */
export default defineConfig({
  testDir: ".",
  testMatch: "*.spec.ts",
  fullyParallel: false,
  workers: 1,
  retries: isCI ? 1 : 0,
  forbidOnly: isCI,
  timeout: 120_000,
  expect: { timeout: 10_000 },
  reporter: isCI ? [["github"], ["html", { outputFolder: "playwright-report", open: "never" }]] : "list",
  outputDir: "test-results",
  use: {
    baseURL: process.env.E2E_BASE_URL ?? "http://127.0.0.1:3000",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    locale: "zh-TW",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});
