import { describe, expect, it, vi } from "vitest";

import { jsonResponse, readyOk, readyUnavailable } from "@/test/helpers";
import { apiFetch, getReady, toDependencyChecks } from "./api-client";

const opts = (fetchImpl: unknown) => ({ baseUrl: "http://api.test/", fetchImpl: fetchImpl as typeof fetch });

describe("apiFetch", () => {
  it("成功回應解出 data 與 meta，並去掉 baseUrl 結尾斜線", async () => {
    const fetchImpl = vi.fn(async () => jsonResponse({ success: true, data: { x: 1 }, meta: { page: 2 } }));
    const result = await apiFetch<{ x: number }>("/thing", {}, opts(fetchImpl));
    expect(result).toEqual({ ok: true, status: 200, data: { x: 1 }, meta: { page: 2 } });
    expect(fetchImpl).toHaveBeenCalledWith(
      "http://api.test/thing",
      expect.objectContaining({ headers: expect.objectContaining({ Accept: "application/json" }) }),
    );
  });

  it("失敗回應解出 error（含 details）", async () => {
    const body = { success: false, error: { code: "NOT_FOUND", message: "找不到", details: [] } };
    const result = await apiFetch("/x", {}, opts(async () => jsonResponse(body, 404)));
    expect(result).toEqual({ ok: false, kind: "http", status: 404, error: body.error });
  });

  it("error.details 不是陣列時補成空陣列", async () => {
    const body = { success: false, error: { code: "HTTP_ERROR", message: "壞了", details: null } };
    const result = await apiFetch("/x", {}, opts(async () => jsonResponse(body, 500)));
    expect(result).toMatchObject({ ok: false, kind: "http", error: { details: [] } });
  });

  it("fetch 丟例外 → network", async () => {
    const result = await apiFetch("/x", {}, opts(async () => Promise.reject(new TypeError("boom"))));
    expect(result).toEqual({ ok: false, kind: "network", message: "boom" });
  });

  it("不是 JSON → invalid-response", async () => {
    const result = await apiFetch("/x", {}, opts(async () => new Response("<html>", { status: 502 })));
    expect(result).toMatchObject({ ok: false, kind: "invalid-response", status: 502 });
  });

  it("JSON 但格式不符 → invalid-response", async () => {
    const result = await apiFetch("/x", {}, opts(async () => jsonResponse({ hello: "world" })));
    expect(result).toMatchObject({ ok: false, kind: "invalid-response", status: 200 });
  });

  it("2xx 卻是 success:false 形狀 → 當成 http 錯誤", async () => {
    const body = { success: false, error: { code: "X", message: "m", details: [] } };
    const result = await apiFetch("/x", {}, opts(async () => jsonResponse(body, 200)));
    expect(result).toMatchObject({ ok: false, kind: "http" });
  });
});

describe("getReady", () => {
  it("200 回 ReadyStatus", async () => {
    const result = await getReady(opts(async () => jsonResponse(readyOk)));
    expect(result.ok && result.data.checks).toHaveLength(2);
  });

  it("503 回 http 錯誤，details 可轉成 DependencyCheck", async () => {
    const result = await getReady(opts(async () => jsonResponse(readyUnavailable, 503)));
    expect(result.ok).toBe(false);
    if (!result.ok && result.kind === "http") {
      expect(result.status).toBe(503);
      expect(toDependencyChecks(result.error.details).map((c) => [c.name, c.status])).toEqual([
        ["database", "ok"],
        ["redis", "error"],
      ]);
    }
  });
});

describe("toDependencyChecks", () => {
  it("略過格式不符的項目並補上缺的欄位", () => {
    expect(toDependencyChecks([null, "x", { name: "redis" }, { name: "redis", status: "ok" }])).toEqual([
      { name: "redis", status: "ok", latency_ms: null, error: null },
    ]);
  });
});
