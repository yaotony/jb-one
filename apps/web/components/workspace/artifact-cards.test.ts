import { describe, expect, it } from "vitest";

import { safeAppLink } from "./artifact-cards";

describe("safeAppLink", () => {
  it("接受 /apps/<code>/test（測試環境）與 /apps/<code>（舊訊息，正式環境）", () => {
    expect(safeAppLink("/apps/leave_a1b2c3/test")).toBe("/apps/leave_a1b2c3/test");
    expect(safeAppLink("/apps/leave_a1b2c3")).toBe("/apps/leave_a1b2c3");
  });

  it("其他一律不連結", () => {
    expect(safeAppLink("/apps/leave_a1b2c3/testing")).toBeNull();
    expect(safeAppLink("/apps/leave_a1b2c3/test/request_list")).toBeNull();
    expect(safeAppLink("https://evil.example.com/apps/leave")).toBeNull();
    expect(safeAppLink(null)).toBeNull();
  });
});
