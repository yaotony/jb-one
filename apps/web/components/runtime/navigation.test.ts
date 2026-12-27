import type { RuntimeManifest } from "@jb-one/shared-types";
import { describe, expect, it } from "vitest";

import { makeRecord, manifest } from "@/test/runtime-fixtures";

import {
  afterDeleteHref,
  appHref,
  afterSaveHref,
  canDeleteRecord,
  createHref,
  editHref,
  findEntityPage,
  pageHref,
  rowHref,
} from "./navigation";

const workRequest = manifest.entities[0]!;
const without = (type: string): RuntimeManifest => ({
  ...manifest,
  pages: manifest.pages.filter((page) => page.type !== type),
});

describe("navigation", () => {
  it("findEntityPage：第一個同類型且同實體的頁面", () => {
    expect(findEntityPage(manifest, "work_request", "detail")?.code).toBe("request_detail");
    expect(findEntityPage(manifest, "asset", "detail")).toBeUndefined();
    const two: RuntimeManifest = {
      ...manifest,
      pages: [{ ...manifest.pages[1]!, code: "form_b" }, ...manifest.pages],
    };
    expect(findEntityPage(two, "work_request", "form")?.code).toBe("form_b");
  });

  it("pageHref 會編碼；正式環境 /apps/{code}、測試環境 /apps/{code}/test", () => {
    expect(pageHref("a/b", "production")).toBe("/apps/a%2Fb");
    expect(pageHref("it_request", "production", "p", "r 1")).toBe("/apps/it_request/p/r%201");
    expect(pageHref("a/b", "test")).toBe("/apps/a%2Fb/test");
    expect(pageHref("it_request", "test", "p", "r 1")).toBe("/apps/it_request/test/p/r%201");
    expect(appHref("it_request", "test")).toBe("/apps/it_request/test");
  });

  it("測試環境的所有連結都帶 /test", () => {
    expect(rowHref(manifest, "it_request", "test", "work_request", "r-1")).toBe(
      "/apps/it_request/test/request_detail/r-1",
    );
    expect(createHref(manifest, "it_request", "test", workRequest)).toBe("/apps/it_request/test/request_form");
    expect(afterDeleteHref(manifest, "it_request", "test", "work_request")).toBe("/apps/it_request/test/request_list");
  });

  it("列表點列：有 detail 頁才可點", () => {
    expect(rowHref(manifest, "it_request", "production", "work_request", "r-1")).toBe("/apps/it_request/request_detail/r-1");
    expect(rowHref(without("detail"), "it_request", "production", "work_request", "r-1")).toBeUndefined();
  });

  it("新增：實體 actions 含 create 且有 form 頁", () => {
    expect(createHref(manifest, "it_request", "production", workRequest)).toBe("/apps/it_request/request_form");
    expect(createHref(manifest, "it_request", "production", { ...workRequest, actions: ["read"] })).toBeUndefined();
    expect(createHref(without("form"), "it_request", "production", workRequest)).toBeUndefined();
  });

  it("編輯：record.actions 含 update 且有 form 頁", () => {
    expect(editHref(manifest, "it_request", "production", "work_request", makeRecord())).toBe("/apps/it_request/request_form/r-1");
    expect(editHref(manifest, "it_request", "production", "work_request", makeRecord({ actions: ["delete"] }))).toBeUndefined();
    expect(editHref(without("form"), "it_request", "production", "work_request", makeRecord())).toBeUndefined();
  });

  it("刪除：record.actions 含 delete", () => {
    expect(canDeleteRecord(makeRecord())).toBe(true);
    expect(canDeleteRecord(makeRecord({ actions: ["update"] }))).toBe(false);
  });

  it("新增或編輯成功 → detail 頁，沒有就回列表；刪除成功 → 第一個 list 頁", () => {
    expect(afterSaveHref(manifest, "it_request", "production", "work_request", "r-9")).toBe("/apps/it_request/request_detail/r-9");
    expect(afterSaveHref(without("detail"), "it_request", "production", "work_request", "r-9")).toBe("/apps/it_request/request_list");
    expect(afterDeleteHref(manifest, "it_request", "production", "work_request")).toBe("/apps/it_request/request_list");
    expect(afterDeleteHref(without("list"), "it_request", "production", "work_request")).toBe("/apps/it_request");
  });
});
