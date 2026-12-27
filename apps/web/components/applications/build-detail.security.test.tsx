import type { SecurityFinding } from "@jb-one/shared-types";
import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { mockApi, ok, fail } from "@/test/admin-helpers";
import { makeBuild, makeCheck } from "@/test/code-service-fixtures";

import { BuildDetail } from "./build-detail";

const finding = (over: Partial<SecurityFinding> = {}): SecurityFinding => ({
  id: "f-1",
  build_id: "b-1",
  application_id: "a-1",
  service_id: "s-1",
  service_name: "leave_api",
  tool: "semgrep",
  rule_id: "python.lang.security.sql-injection",
  severity: "high",
  file: "app/db.py",
  line: 42,
  package: null,
  installed_version: null,
  fixed_version: null,
  message: "字串拼接 SQL",
  fingerprint: "fp-1",
  exception_id: null,
  created_at: "2026-12-24T03:04:18Z",
  ...over,
});

const scanChecks = [
  makeCheck({ name: "semgrep", label: "Semgrep（原始碼規則）", status: "failed", summary: "1 個 High" }),
  makeCheck({ name: "trivy_image", label: "Trivy（image 弱點）", status: "error", summary: "弱點資料庫已過期" }),
  makeCheck({ name: "gitleaks", label: "gitleaks（秘密掃描）", status: "passed", summary: "沒有秘密" }),
];

describe("BuildDetail 安全掃描", () => {
  it("顯示三項掃描檢查（含「無法執行」）與 findings 表，被例外蓋掉的標示「已例外」", async () => {
    const { calls } = mockApi({
      "GET /api/v1/builds/b-1": () => ok(makeBuild({ status: "failed", checks: scanChecks })),
      "GET /api/v1/builds/b-1/findings": () =>
        ok(
          [
            finding(),
            finding({
              id: "f-2",
              tool: "trivy_image",
              rule_id: "CVE-2026-0001",
              severity: "critical",
              file: null,
              line: null,
              package: "openssl",
              installed_version: "3.0.1",
              fixed_version: "3.0.9",
              exception_id: "ex-1",
            }),
          ],
          { total: 2 },
        ),
    });
    render(<BuildDetail buildId="b-1" />);

    const checks = await screen.findByRole("list", { name: "檢查結果" });
    expect(within(checks).getByText("Semgrep（原始碼規則）")).toBeInTheDocument();
    expect(within(checks).getByText("Trivy（image 弱點）")).toBeInTheDocument();
    expect(within(checks).getByText("gitleaks（秘密掃描）")).toBeInTheDocument();
    expect(within(checks).getByText("無法執行")).toBeInTheDocument();
    expect(within(checks).getByText("未通過")).toBeInTheDocument();

    const table = await screen.findByRole("table", { name: "掃描發現" });
    const rows = within(table).getAllByRole("row");
    const semgrep = rows[1]!;
    expect(semgrep).toHaveTextContent("High");
    expect(semgrep).toHaveTextContent("Semgrep");
    expect(semgrep).toHaveTextContent("python.lang.security.sql-injection");
    expect(semgrep).toHaveTextContent("app/db.py:42");
    expect(semgrep).not.toHaveTextContent("已例外");
    const trivy = rows[2]!;
    expect(trivy).toHaveTextContent("Critical");
    expect(trivy).toHaveTextContent("openssl 3.0.1 → 3.0.9");
    expect(trivy).toHaveTextContent("已例外");
    expect(calls.some((call) => call.key === "GET /api/v1/builds/b-1/findings")).toBe(true);
  });

  it("沒有 finding 時顯示空狀態文案", async () => {
    mockApi({
      "GET /api/v1/builds/b-1": () => ok(makeBuild({ checks: scanChecks })),
      "GET /api/v1/builds/b-1/findings": () => ok([], { total: 0 }),
    });
    render(<BuildDetail buildId="b-1" />);
    expect(await screen.findByText("這次建置沒有掃描發現。")).toBeInTheDocument();
    expect(screen.queryByRole("table", { name: "掃描發現" })).not.toBeInTheDocument();
  });

  it("沒有掃描檢查時不呼叫 findings", async () => {
    const { calls } = mockApi({ "GET /api/v1/builds/b-1": () => ok(makeBuild()) });
    render(<BuildDetail buildId="b-1" />);
    await screen.findByRole("list", { name: "檢查結果" });
    expect(calls.map((call) => call.key)).toEqual(["GET /api/v1/builds/b-1"]);
  });

  it("findings 讀取失敗時顯示錯誤", async () => {
    mockApi({
      "GET /api/v1/builds/b-1": () => ok(makeBuild({ checks: scanChecks })),
      "GET /api/v1/builds/b-1/findings": () => fail(404, "NOT_FOUND", "找不到建置"),
    });
    render(<BuildDetail buildId="b-1" />);
    expect(await screen.findByText("無法載入掃描發現")).toBeInTheDocument();
  });
});
