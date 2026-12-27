import { beforeEach, describe, expect, it, vi } from "vitest";

import { apiFail, apiOk, jsonResponse } from "@/test/helpers";

import { API_URL, RUNTIME_URL } from "./config";
import { clearSession, getAccessToken, setAccessToken } from "./auth/session";
import {
  createRecord,
  deleteRecord,
  getManifest,
  getRecord,
  getRecordHistory,
  buildReportParams,
  downloadReport,
  getReportData,
  parseContentDispositionFilename,
  listDirectoryDepartments,
  listRecords,
  searchDirectoryUsers,
  updateRecord,
} from "./runtime-api";

beforeEach(() => {
  clearSession();
});

describe("runtime-api", () => {
  it("RUNTIME_URL 預設 127.0.0.1:8001", () => {
    expect(RUNTIME_URL).toBe("http://127.0.0.1:8001");
  });

  it("getManifest 打 runtime base URL 的 manifest 路徑（測試環境 /runtime/test），帶 Authorization", async () => {
    setAccessToken("tok");
    const fetchImpl = vi.fn(async () => jsonResponse(apiOk({ app: {} })));
    const result = await getManifest("it_request", "test", { fetchImpl: fetchImpl as unknown as typeof fetch });
    expect(result.ok).toBe(true);
    const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe(`${RUNTIME_URL}/runtime/test/apps/it_request/manifest`);
    expect(init.headers).toMatchObject({ Authorization: "Bearer tok" });
  });

  it("getManifest：正式環境走 /runtime/prod，不帶 ?env=", async () => {
    const fetchImpl = vi.fn(async () => jsonResponse(apiOk({ app: {} })));
    await getManifest("it_request", "production", { fetchImpl: fetchImpl as unknown as typeof fetch });
    expect((fetchImpl.mock.calls[0] as unknown as [string])[0]).toBe(
      `${RUNTIME_URL}/runtime/prod/apps/it_request/manifest`,
    );
  });

  it("應用代碼會 URL 編碼", async () => {
    const fetchImpl = vi.fn(async () => jsonResponse(apiOk({})));
    await getManifest("a/b", "test", { fetchImpl: fetchImpl as unknown as typeof fetch });
    expect((fetchImpl.mock.calls[0] as unknown as [string])[0]).toContain("/runtime/test/apps/a%2Fb/manifest");
  });

  it("runtime 回 401：refresh 打到平台 API（不是 runtime）再用新 token 重試", async () => {
    setAccessToken("old");
    const fetchImpl = vi.fn(async (url: string, init: RequestInit) => {
      if (url === `${API_URL}/api/v1/auth/refresh`) {
        return jsonResponse(apiOk({ access_token: "new", token_type: "bearer", expires_in: 900 }));
      }
      const auth = (init.headers as Record<string, string>).Authorization;
      return auth === "Bearer new"
        ? jsonResponse(apiOk({ app: {} }))
        : jsonResponse(apiFail("UNAUTHORIZED", "登入已失效，請重新登入"), 401);
    });

    const result = await getManifest("it_request", "test", {
      fetchImpl: fetchImpl as unknown as typeof fetch,
      onSessionExpired: vi.fn(),
    });

    expect(result.ok).toBe(true);
    expect(fetchImpl.mock.calls.map(([url]) => url)).toEqual([
      `${RUNTIME_URL}/runtime/test/apps/it_request/manifest`,
      `${API_URL}/api/v1/auth/refresh`,
      `${RUNTIME_URL}/runtime/test/apps/it_request/manifest`,
    ]);
    expect(getAccessToken()).toBe("new");
  });
});

describe("runtime-api：資料列與名錄", () => {
  const base = `${RUNTIME_URL}/runtime/test/apps/it_request`;

  function call(index = 0, fetchImpl: ReturnType<typeof vi.fn>) {
    const [url, init] = fetchImpl.mock.calls[index] as unknown as [string, RequestInit | undefined];
    return { url: new URL(url), init: init ?? {} };
  }
  const makeFetch = (data: unknown = [], meta: Record<string, unknown> = {}) =>
    vi.fn(async () => jsonResponse({ success: true, data, meta }));
  const asFetch = (fn: ReturnType<typeof vi.fn>) => ({ fetchImpl: fn as unknown as typeof fetch });

  it("listRecords：沒有條件時不帶 query（也不帶 env）；meta 轉成數字", async () => {
    setAccessToken("tok");
    const fetchImpl = makeFetch([{ id: "r-1" }], { page: 2, page_size: 10, total: 31 });
    const result = await listRecords("it_request", "test", "work_request", {}, asFetch(fetchImpl));
    const { url, init } = call(0, fetchImpl);
    expect(`${url.origin}${url.pathname}`).toBe(`${base}/entities/work_request/records`);
    expect(url.search).toBe("");
    expect(init.method).toBeUndefined();
    expect((init.headers as Record<string, string>).Authorization).toBe("Bearer tok");
    expect(result.ok && result.data).toEqual({ items: [{ id: "r-1" }], meta: { page: 2, page_size: 10, total: 31 } });
  });

  it("listRecords：組 list_page、q、sort、page、filter（可重複、gte／lte／contains）", async () => {
    const fetchImpl = makeFetch();
    await listRecords(
      "it_request",
      "test",
      "work_request",
      {
        list_page: "request_list",
        q: "  電腦 ",
        sort: "-created_at",
        page: 3,
        page_size: 50,
        filters: {
          category: ["a", "b"],
          estimated_hours: { gte: "1", lte: "9" },
          title: { contains: "x" },
          empty: { gte: "" },
        },
      },
      asFetch(fetchImpl),
    );
    const { searchParams: p } = call(0, fetchImpl).url;
    expect(p.has("env")).toBe(false);
    expect(p.get("list_page")).toBe("request_list");
    expect(p.get("q")).toBe("電腦");
    expect(p.get("sort")).toBe("-created_at");
    expect(p.get("page")).toBe("3");
    expect(p.get("page_size")).toBe("50");
    expect(p.getAll("filter[category]")).toEqual(["a", "b"]);
    expect(p.get("filter[estimated_hours][gte]")).toBe("1");
    expect(p.get("filter[estimated_hours][lte]")).toBe("9");
    expect(p.get("filter[title][contains]")).toBe("x");
    expect([...p.keys()].some((key) => key.startsWith("filter[empty]"))).toBe(false);
  });

  it("正式環境：列表、單筆、名錄都走 /runtime/prod", async () => {
    const fetchImpl = makeFetch([]);
    await listRecords("it_request", "production", "work_request", {}, asFetch(fetchImpl));
    await getRecord("it_request", "production", "work_request", "r-1", asFetch(fetchImpl));
    await listDirectoryDepartments("it_request", "production", asFetch(fetchImpl));
    expect(call(0, fetchImpl).url.pathname).toBe("/runtime/prod/apps/it_request/entities/work_request/records");
    expect(call(1, fetchImpl).url.pathname).toBe("/runtime/prod/apps/it_request/entities/work_request/records/r-1");
    expect(call(2, fetchImpl).url.pathname).toBe("/runtime/prod/apps/it_request/directory/departments");
  });

  it("listRecords：空白的 q 不送", async () => {
    const fetchImpl = makeFetch();
    await listRecords("it_request", "test", "work_request", { q: "   " }, asFetch(fetchImpl));
    expect(call(0, fetchImpl).url.searchParams.has("q")).toBe(false);
  });

  it("listRecords：代碼會 URL 編碼；失敗原樣回傳", async () => {
    const fetchImpl = vi.fn(async () => jsonResponse(apiFail("FORBIDDEN", "沒有權限"), 403));
    const result = await listRecords("a/b", "test", "c d", {}, asFetch(fetchImpl));
    expect(call(0, fetchImpl).url.pathname).toBe("/runtime/test/apps/a%2Fb/entities/c%20d/records");
    expect(result.ok).toBe(false);
  });

  it("getRecord：GET 單筆，不帶 env", async () => {
    const fetchImpl = makeFetch({ id: "r-1" });
    await getRecord("it_request", "test", "work_request", "r-1", asFetch(fetchImpl));
    const { url, init } = call(0, fetchImpl);
    expect(url.pathname).toBe("/runtime/test/apps/it_request/entities/work_request/records/r-1");
    expect(url.search).toBe("");
    expect(init.method).toBeUndefined();
  });

  it("createRecord：POST JSON", async () => {
    const fetchImpl = makeFetch({ id: "r-1" });
    await createRecord("it_request", "test", "work_request", { title: "x", progress: 1, closed_at: null }, asFetch(fetchImpl));
    const { url, init } = call(0, fetchImpl);
    expect(url.pathname).toBe("/runtime/test/apps/it_request/entities/work_request/records");
    expect(url.search).toBe("");
    expect(init.method).toBe("POST");
    expect((init.headers as Record<string, string>)["Content-Type"]).toBe("application/json");
    expect(JSON.parse(init.body as string)).toEqual({ title: "x", progress: 1, closed_at: null });
  });

  it("updateRecord：PATCH JSON；deleteRecord：DELETE", async () => {
    const fetchImpl = makeFetch({ id: "r-1" });
    await updateRecord("it_request", "test", "work_request", "r-1", { title: "y" }, asFetch(fetchImpl));
    await deleteRecord("it_request", "test", "work_request", "r-1", asFetch(fetchImpl));
    const patch = call(0, fetchImpl);
    expect(patch.url.pathname).toBe("/runtime/test/apps/it_request/entities/work_request/records/r-1");
    expect(patch.init.method).toBe("PATCH");
    expect(JSON.parse(patch.init.body as string)).toEqual({ title: "y" });
    const del = call(1, fetchImpl);
    expect(del.url.pathname).toBe("/runtime/test/apps/it_request/entities/work_request/records/r-1");
    expect(del.url.search).toBe("");
    expect(del.init.method).toBe("DELETE");
    expect(del.init.body).toBeUndefined();
  });

  it("getRecordHistory：GET …/history", async () => {
    const fetchImpl = makeFetch([]);
    await getRecordHistory("it_request", "test", "work_request", "r-1", asFetch(fetchImpl));
    const { url } = call(0, fetchImpl);
    expect(url.pathname).toBe("/runtime/test/apps/it_request/entities/work_request/records/r-1/history");
    expect(url.search).toBe("");
  });

  it("searchDirectoryUsers：q、department_id、limit；沒有值就不送", async () => {
    const fetchImpl = makeFetch([]);
    await searchDirectoryUsers("it_request", "test", { q: " wa ", department_id: "d-1", limit: 20 }, asFetch(fetchImpl));
    await searchDirectoryUsers("it_request", "test", {}, asFetch(fetchImpl));
    const first = call(0, fetchImpl).url;
    expect(first.pathname).toBe("/runtime/test/apps/it_request/directory/users");
    expect(first.searchParams.has("env")).toBe(false);
    expect(first.searchParams.get("q")).toBe("wa");
    expect(first.searchParams.get("department_id")).toBe("d-1");
    expect(first.searchParams.get("limit")).toBe("20");
    expect(call(1, fetchImpl).url.search).toBe("");
  });

  it("listDirectoryDepartments：GET /directory/departments", async () => {
    const fetchImpl = makeFetch([]);
    await listDirectoryDepartments("it_request", "test", asFetch(fetchImpl));
    const { url } = call(0, fetchImpl);
    expect(url.pathname).toBe("/runtime/test/apps/it_request/directory/departments");
    expect(url.search).toBe("");
  });

  it("401 時 refresh 打平台 API，再重試 runtime", async () => {
    setAccessToken("old");
    const fetchImpl = vi.fn(async (url: string, init: RequestInit) => {
      if (url === `${API_URL}/api/v1/auth/refresh`) {
        return jsonResponse(apiOk({ access_token: "new", token_type: "bearer", expires_in: 900 }));
      }
      return (init.headers as Record<string, string>).Authorization === "Bearer new"
        ? jsonResponse(apiOk([]))
        : jsonResponse(apiFail("UNAUTHORIZED", "登入已失效"), 401);
    });
    const result = await listDirectoryDepartments("it_request", "test", { ...asFetch(fetchImpl), onSessionExpired: vi.fn() });
    expect(result.ok).toBe(true);
    expect(fetchImpl.mock.calls.map(([url]) => String(url).split("?")[0])).toEqual([
      `${base}/directory/departments`,
      `${API_URL}/api/v1/auth/refresh`,
      `${base}/directory/departments`,
    ]);
  });
});

describe("報表 API", () => {
  it("buildReportParams：range 與 from／to 互斥（有 range 就只送 range），空字串不送", () => {
    expect(buildReportParams({}).toString()).toBe("");
    expect(buildReportParams({ range: "last_month", department_id: "d-1" }).toString()).toBe(
      "range=last_month&department_id=d-1",
    );
    expect(buildReportParams({ range: "all", from: "2026-01-01", to: "2026-01-31" }).toString()).toBe("range=all");
    expect(buildReportParams({ from: "2026-01-01", to: "", page: 2, page_size: 50 }).toString()).toBe(
      "from=2026-01-01&page=2&page_size=50",
    );
  });

  it("getReportData：打 reports/{report}，meta 轉成數字與布林", async () => {
    setAccessToken("tok");
    const fetchImpl = vi.fn(async () =>
      jsonResponse({
        success: true,
        data: { code: "r", rows: [] },
        meta: { total: 3, truncated: true, max_rows: 5000, page: 2, page_size: 50 },
      }),
    );
    const result = await getReportData("it_request", "production", "a/b", { range: "this_year", page_size: 50 }, {
      fetchImpl: fetchImpl as unknown as typeof fetch,
    });
    expect((fetchImpl.mock.calls[0] as unknown as [string])[0]).toBe(
      `${RUNTIME_URL}/runtime/prod/apps/it_request/reports/a%2Fb?range=this_year&page_size=50`,
    );
    expect(result.ok && result.data.meta).toEqual({ total: 3, truncated: true, max_rows: 5000, page: 2, page_size: 50 });
  });

  it("parseContentDispositionFilename：filename* 優先、只有 filename、都沒有是 null", () => {
    expect(
      parseContentDispositionFilename(`attachment; filename="r_20261228.xlsx"; filename*=UTF-8''%E5%88%86%E9%A1%9E.xlsx`),
    ).toBe("分類.xlsx");
    expect(parseContentDispositionFilename('attachment; filename="r_20261228.xlsx"')).toBe("r_20261228.xlsx");
    expect(parseContentDispositionFilename("attachment; filename=plain.pdf")).toBe("plain.pdf");
    expect(parseContentDispositionFilename("attachment")).toBeNull();
    expect(parseContentDispositionFilename(null)).toBeNull();
  });

  it("downloadReport：帶 token 與 format、不帶分頁；沒有 Content-Disposition 用預設檔名", async () => {
    setAccessToken("tok");
    const fetchImpl = vi.fn(async () => new Response("bytes", { status: 200, headers: { "X-Report-Truncated": "true" } }));
    const result = await downloadReport("it_request", "test", "by_cat", "pdf", { range: "last_month", page: 3, page_size: 50 }, {
      fetchImpl: fetchImpl as unknown as typeof fetch,
    });
    const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe(`${RUNTIME_URL}/runtime/test/apps/it_request/reports/by_cat/export?range=last_month&format=pdf`);
    expect(init.headers).toMatchObject({ Authorization: "Bearer tok" });
    expect(result).toMatchObject({ ok: true, filename: "by_cat.pdf", truncated: true });
  });

  it("downloadReport：401 時 refresh 一次再重試", async () => {
    setAccessToken("old");
    const fetchImpl = vi.fn(async (url: string, init: RequestInit) => {
      if (url === `${API_URL}/api/v1/auth/refresh`) {
        return jsonResponse(apiOk({ access_token: "new", token_type: "bearer", expires_in: 900 }));
      }
      const auth = (init.headers as Record<string, string>).Authorization;
      return auth === "Bearer new"
        ? new Response("x", { status: 200, headers: { "Content-Disposition": 'attachment; filename="a.xlsx"' } })
        : jsonResponse(apiFail("UNAUTHORIZED", "expired"), 401);
    });
    const result = await downloadReport("it_request", "production", "r", "xlsx", {}, {
      fetchImpl: fetchImpl as unknown as typeof fetch,
    });
    expect(result).toMatchObject({ ok: true, filename: "a.xlsx" });
    expect(getAccessToken()).toBe("new");
  });

  it("downloadReport：失敗回 status 與錯誤碼", async () => {
    const fetchImpl = vi.fn(async () => jsonResponse(apiFail("REPORT_TOO_LARGE", "檔案太大"), 413));
    const result = await downloadReport("it_request", "production", "r", "xlsx", {}, {
      fetchImpl: fetchImpl as unknown as typeof fetch,
    });
    expect(result).toEqual({ ok: false, status: 413, code: "REPORT_TOO_LARGE", message: "檔案太大" });
  });
});
