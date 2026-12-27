import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import TestRuntimePage, { metadata as testMetadata } from "@/app/apps/[code]/test/[[...page]]/page";
import ProductionRuntimePage, { metadata as productionMetadata } from "@/app/apps/[code]/[[...page]]/page";
import { clearSession, setAccessToken } from "@/lib/auth/session";

import { apiOk, jsonResponse } from "./helpers";
import { emptyApprovals, listResponse, makeRecord, manifest } from "./runtime-fixtures";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }) }));
vi.mock("@/components/auth/auth-provider", () => ({ useAuth: () => ({ status: "authenticated" }) }));

function stubFetch() {
  const fetchImpl = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes("/manifest")) return jsonResponse(apiOk(manifest));
    if (url.includes("/history")) return jsonResponse(apiOk([]));
    if (url.includes("/approvals")) return jsonResponse(apiOk(emptyApprovals));
    if (/\/records\/[^/?]+(\?|$)/.test(url)) return jsonResponse(apiOk(makeRecord({ id: "r-1" })));
    return listResponse([]);
  });
  vi.stubGlobal("fetch", fetchImpl);
  return fetchImpl;
}

const calledUrls = (fetchImpl: ReturnType<typeof stubFetch>) => fetchImpl.mock.calls.map(([url]) => String(url));

describe("應用執行路由：正式與測試環境", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
    clearSession();
    setAccessToken("tok");
  });

  it("/apps/{code}：正式環境，打 /runtime/prod，標題「應用」", async () => {
    const fetchImpl = stubFetch();
    render(await ProductionRuntimePage({ params: Promise.resolve({ code: "it_request", page: ["request_list"] }) }));

    expect(await screen.findByRole("heading", { level: 1, name: "需求單列表" })).toBeInTheDocument();
    expect(screen.getByTestId("runtime-shell")).toHaveAttribute("data-environment", "production");
    expect(screen.getByRole("note", { name: "環境標示" })).toHaveTextContent("正式環境");
    const urls = calledUrls(fetchImpl);
    expect(urls.some((url) => url.includes("/runtime/prod/apps/it_request/manifest"))).toBe(true);
    expect(urls.some((url) => url.includes("/runtime/test/"))).toBe(false);
    expect(productionMetadata.title).toBe("應用");
  });

  it("/apps/{code}/test：測試環境，打 /runtime/test，標題「應用（測試環境）」", async () => {
    const fetchImpl = stubFetch();
    render(await TestRuntimePage({ params: Promise.resolve({ code: "it_request", page: ["request_list"] }) }));

    expect(await screen.findByRole("heading", { level: 1, name: "需求單列表" })).toBeInTheDocument();
    expect(screen.getByTestId("runtime-shell")).toHaveAttribute("data-environment", "test");
    expect(screen.getByRole("note", { name: "測試環境提示" })).toHaveTextContent("測試環境・資料可能被重設");
    const urls = calledUrls(fetchImpl);
    expect(urls.some((url) => url.includes("/runtime/test/apps/it_request/manifest"))).toBe(true);
    expect(urls.some((url) => url.includes("/runtime/prod/"))).toBe(false);
    expect(testMetadata.title).toBe("應用（測試環境）");
  });

  it("測試環境的明細頁：page 與記錄 id 取自 catch-all 的第 1、2 段", async () => {
    const fetchImpl = stubFetch();
    render(await TestRuntimePage({ params: Promise.resolve({ code: "it_request", page: ["request_detail", "r-1"] }) }));
    await screen.findByRole("navigation", { name: "應用選單" });
    // 明細的記錄是 manifest 之後才取，等它發出
    await waitFor(() =>
      expect(
        calledUrls(fetchImpl).some((url) => url.includes("/runtime/test/apps/it_request/entities/work_request/records/r-1")),
      ).toBe(true),
    );
  });
});
