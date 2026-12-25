import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { jsonResponse, readyOk, readyUnavailable } from "@/test/helpers";
import { HealthCard } from "./health-card";

const options = (fetchImpl: typeof fetch) => ({ baseUrl: "http://api.test", fetchImpl });

describe("HealthCard", () => {
  it("載入中顯示 loading", () => {
    const pending = vi.fn(() => new Promise<Response>(() => {})) as unknown as typeof fetch;
    render(<HealthCard clientOptions={options(pending)} />);
    expect(screen.getByRole("status")).toHaveTextContent("正在檢查後端");
  });

  it("200：逐項顯示 name／status／latency_ms", async () => {
    const fetchImpl = vi.fn(async () => jsonResponse(readyOk)) as unknown as typeof fetch;
    render(<HealthCard clientOptions={options(fetchImpl)} />);

    expect(await screen.findByText("所有依賴都可用")).toBeInTheDocument();
    expect(fetchImpl).toHaveBeenCalledWith("http://api.test/health/ready", expect.anything());

    const rows = screen.getAllByRole("row").slice(1);
    expect(rows).toHaveLength(2);
    expect(within(rows[0]!).getByText("database")).toBeInTheDocument();
    expect(within(rows[0]!).getByText("3.2 ms")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("redis")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("1.1 ms")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("503：標出失敗項並逐項顯示", async () => {
    const fetchImpl = vi.fn(async () => jsonResponse(readyUnavailable, 503)) as unknown as typeof fetch;
    render(<HealthCard clientOptions={options(fetchImpl)} />);

    expect(await screen.findByRole("alert")).toHaveTextContent("後端回報有依賴不可用（503）");
    expect(screen.getByRole("alert")).toHaveTextContent("依賴服務不可用：redis");

    const rows = screen.getAllByRole("row").slice(1);
    expect(within(rows[0]!).getByText("ok")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("error")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("timeout")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("—")).toBeInTheDocument();
  });

  it("網路錯誤：顯示無法連線與處理方式", async () => {
    const fetchImpl = vi.fn(async () => {
      throw new TypeError("Failed to fetch");
    }) as unknown as typeof fetch;
    render(<HealthCard clientOptions={options(fetchImpl)} />);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("無法取得後端健康狀態");
    expect(alert).toHaveTextContent("無法連線到後端（Failed to fetch）");
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("按「重新檢查」會再打一次", async () => {
    const fetchImpl = vi
      .fn()
      .mockRejectedValueOnce(new TypeError("Failed to fetch"))
      .mockResolvedValueOnce(jsonResponse(readyOk)) as unknown as typeof fetch;
    render(<HealthCard clientOptions={options(fetchImpl)} />);

    await screen.findByRole("alert");
    await userEvent.click(screen.getByRole("button", { name: "重新檢查" }));
    expect(await screen.findByText("所有依賴都可用")).toBeInTheDocument();
    expect(fetchImpl).toHaveBeenCalledTimes(2);
  });
});
