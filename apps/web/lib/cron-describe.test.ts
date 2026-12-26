import { describe, expect, it } from "vitest";

import { describeCron } from "./cron-describe";

describe("describeCron", () => {
  it.each([
    ["* * * * *", "每分鐘"],
    ["*/15 * * * *", "每 15 分鐘"],
    ["0 9 * * *", "每天 09:00"],
    [" 30  18 * * * ", "每天 18:30"],
    ["0 9 * * 1", "每週一 09:00"],
    ["5 8 * * 0", "每週日 08:05"],
    ["0 9 * * 1-5", "每週一至週五 09:00"],
    ["0 6 1 * *", "每月 1 日 06:00"],
  ])("%s → %s", (expr, text) => {
    expect(describeCron(expr)).toEqual({ ok: true, text });
  });

  it("其他寫法列出各欄位", () => {
    expect(describeCron("0 9,18 * 1-6 *")).toEqual({
      ok: true,
      text: "分：0，時：9,18，日：*，月：1-6，週：*",
    });
  });

  it.each(["0 9 * *", "0 0 9 * * *", "@daily", "0 9 * JAN *", ""])("格式錯誤：%s", (expr) => {
    const result = describeCron(expr);
    expect(result.ok).toBe(false);
  });
});
