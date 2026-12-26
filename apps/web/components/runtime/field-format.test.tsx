import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { manifest } from "@/test/runtime-fixtures";

import { resolveField } from "./entity-fields";
import { FieldValue, formatDateTime, formatDecimal } from "./field-format";

const entity = manifest.entities[0]!;

function show(code: string, value: string | number | boolean | null, display?: string | null) {
  return render(<FieldValue field={resolveField(entity, code)} value={value} display={display} entity={entity} />);
}

describe("field-format", () => {
  it("decimal 依 scale 補齊小數位（不經浮點數）", () => {
    expect(formatDecimal("3", 1)).toBe("3.0");
    expect(formatDecimal("12.5", 2)).toBe("12.50");
    expect(formatDecimal("0.1234567890123", 1)).toBe("0.1234567890123");
    expect(formatDecimal(7, 0)).toBe("7");
  });

  it("datetime 顯示 Asia/Taipei 的 YYYY-MM-DD HH:mm", () => {
    expect(formatDateTime("2026-12-26T03:00:00+00:00")).toBe("2026-12-26 11:00");
    expect(formatDateTime("2026-12-26T16:30:00Z")).toBe("2026-12-27 00:30");
    expect(formatDateTime("不是日期")).toBe("不是日期");
  });

  it("系統欄位的顯示名稱", () => {
    expect(
      ["state", "created_by", "created_department_id", "created_at", "updated_at"].map((code) => resolveField(entity, code).name),
    ).toEqual(["狀態", "申請人", "申請部門", "建立時間", "更新時間"]);
  });

  it("state 膠囊 tone：final ok、初始 gray、editable bad、其餘 warn", () => {
    for (const [code, name, tone] of [
      ["closed", "已結案", "ok"],
      ["draft", "草稿", "gray"],
      ["pending_manager", "待主管核准", "warn"],
    ] as const) {
      const view = show("state", code);
      expect(screen.getByText(name)).toHaveAttribute("data-tone", tone);
      view.unmount();
    }
    const custom = { ...entity, initial_state: "x" };
    render(<FieldValue field={resolveField(custom, "state")} value="draft" entity={custom} />);
    expect(screen.getByText("草稿")).toHaveAttribute("data-tone", "bad");
  });

  it("enum 找不到選項時顯示原值；boolean 顯示是／否；null 顯示 —", () => {
    show("category", "legacy");
    expect(screen.getByText("legacy")).toBeInTheDocument();
    show("urgent", true);
    expect(screen.getByText("是")).toBeInTheDocument();
    show("urgent", false);
    expect(screen.getByText("否")).toBeInTheDocument();
    show("expected_date", null);
    expect(screen.getByText("—")).toBeInTheDocument();
  });

  it("user 有值但 display 為 null：無法檢視", () => {
    show("assignee", "u-9", null);
    expect(screen.getByText("無法檢視")).toBeInTheDocument();
  });
});
