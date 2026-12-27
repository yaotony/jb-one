import type { DeploymentDetail, VersionCompareData } from "@jb-one/shared-types";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { fail, mockApi, ok } from "@/test/admin-helpers";
import { makeApplication, makeDeployment, makeVersion } from "@/test/application-fixtures";
import { makePreview } from "@/test/release-fixtures";

import { ApplicationVersions } from "./application-versions";

vi.mock("next/navigation", () => ({ usePathname: () => "/applications/a-1" }));

const page = (total: number) => ({ page: 1, page_size: 20, total });
const DIGEST_1 = `sha256:${"a".repeat(64)}`;
const DIGEST_2 = `sha256:${"b".repeat(64)}`;

/** v3 最新、v2 是目前測試版本、v1 較舊。 */
const versions = [
  makeVersion({
    id: "v-3",
    version: 3,
    status: "validated",
    dsl_version: "1.1",
    services: { leave_api: DIGEST_2 },
    created_by: { id: "u-2", employee_no: "E002", username: "bob" },
    source_task_id: "abcdef12-0000-0000-0000-000000000000",
  }),
  makeVersion({ id: "v-2", version: 2, status: "deployed", services: { leave_api: DIGEST_1 }, qa_status: "passed" }),
  makeVersion({ id: "v-1", version: 1, status: "superseded", source_task_id: null, created_by: null }),
];

const compareData: VersionCompareData = {
  from_version: { id: "v-1", version: 1, git_commit_hash: "aaa111", dsl_version: "1.0" },
  to_version: { id: "v-3", version: 3, git_commit_hash: "bbb222", dsl_version: "1.1" },
  services: [
    {
      name: "leave_api",
      status: "changed",
      from_image_digest: DIGEST_1,
      to_image_digest: DIGEST_2,
      files: [
        {
          path: "leave_api/app/main.py",
          status: "modified",
          diff: "@@ -1,2 +1,2 @@\n-old_line = 1\n+new_line = 2\n context",
          truncated: false,
        },
        { path: "leave_api/data.bin", status: "added", diff: null, truncated: true },
      ],
      truncated: false,
    },
    { name: "leave_page", status: "unchanged", from_image_digest: DIGEST_1, to_image_digest: DIGEST_1, files: [], truncated: false },
  ],
  dsl_changes: [
    { path: "$.entities[0].fields[2].label", change: "changed", before: "天數", after: "請假天數" },
    { path: "$.pages[1]", change: "added", before: undefined, after: { name: "report" } },
  ],
  dsl_changes_truncated: false,
};

function routes() {
  return { "GET /api/v1/applications/a-1/versions": () => ok(versions, page(3)) };
}

function makeDetail(over: Partial<DeploymentDetail> = {}): DeploymentDetail {
  return {
    ...makeDeployment({ id: "dep-rb", app_version_id: "v-1", version: 1, status: "queued", rollback_from: "v-2" }),
    application_id: "a-1",
    plan: {},
    log: [],
    ...over,
  };
}

async function renderVersions(over: Parameters<typeof makeApplication>[0] = {}, showPublish = true) {
  render(<ApplicationVersions application={makeApplication(over)} showPublish={showPublish} pollIntervalMs={10} />);
  const table = await screen.findByRole("table", { name: "版本列表" });
  const row = (version: number) =>
    within(table)
      .getAllByRole("row")
      .find((r) => within(r).queryByText(`v${version}`) !== null)!;
  return { row };
}

describe("版本頁：修改摘要（#162）", () => {
  it("長摘要截成兩行，完整內容放在 title", async () => {
    const summary = "新增請假天數欄位並調整簽核流程，".repeat(10);
    mockApi({
      "GET /api/v1/applications/a-1/versions": () =>
        ok([makeVersion({ id: "v-1", version: 1, change_summary: summary })], page(1)),
    });
    await renderVersions();
    const cell = screen.getByTitle(summary);
    expect(cell).toHaveTextContent(summary);
    expect(cell).toHaveClass("line-clamp-2");
  });
});

describe("版本頁：QA 狀態（P5-b1）", () => {
  it("每版顯示 qa_status：未執行／執行中／通過／未通過", async () => {
    mockApi({
      "GET /api/v1/applications/a-1/versions": () =>
        ok(
          [
            makeVersion({ id: "v-4", version: 4, qa_status: "failed" }),
            makeVersion({ id: "v-3", version: 3, qa_status: "running" }),
            makeVersion({ id: "v-2", version: 2, qa_status: "passed" }),
            makeVersion({ id: "v-1", version: 1, qa_status: "not_run" }),
          ],
          page(4),
        ),
    });
    const { row } = await renderVersions();
    expect(screen.getByRole("columnheader", { name: "QA" })).toBeInTheDocument();
    const qa = (version: number) => within(row(version)).getAllByText(/^(未執行|執行中|通過|未通過)$/);
    expect(qa(4).map((e) => e.textContent)).toContain("未通過");
    expect(qa(3).map((e) => e.textContent)).toContain("執行中");
    expect(qa(2).map((e) => e.textContent)).toContain("通過");
    expect(qa(1).map((e) => e.textContent)).toContain("未執行");
  });
});

describe("版本頁：清單", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  it("每版顯示 DSL 版本、各服務 image digest、建立者、來源任務與狀態；標出測試環境目前版本", async () => {
    mockApi(routes());
    const { row } = await renderVersions();

    const current = screen.getByLabelText("測試環境目前版本");
    expect(current).toHaveTextContent("v2");
    expect(current).toHaveTextContent("已部署");

    expect(row(3)).toHaveTextContent("1.1");
    expect(row(3)).toHaveTextContent("leave_api");
    expect(row(3)).toHaveTextContent(`sha256:${"b".repeat(12)}`);
    expect(row(3)).not.toHaveTextContent("b".repeat(13));
    expect(row(3)).toHaveTextContent("bob");
    expect(within(row(3)).getByRole("link", { name: "abcdef12" })).toHaveAttribute(
      "href",
      "/agents/tasks/abcdef12-0000-0000-0000-000000000000",
    );
    expect(within(row(3)).getByText("已驗證")).toBeInTheDocument();
    expect(within(row(2)).getByText("目前測試版本")).toBeInTheDocument();
    expect(within(row(1)).getByText("已取代")).toBeInTheDocument();
  });

  it("每版顯示安全掃描結果（未掃描、通過、未通過、不適用）", async () => {
    mockApi({
      "GET /api/v1/applications/a-1/versions": () =>
        ok(
          [
            makeVersion({ id: "v-4", version: 4, scan_status: "failed" }),
            makeVersion({ id: "v-3", version: 3, scan_status: "passed" }),
            makeVersion({ id: "v-2", version: 2, scan_status: "not_run" }),
            makeVersion({ id: "v-1", version: 1, scan_status: "not_applicable" }),
          ],
          page(4),
        ),
    });
    const { row } = await renderVersions();
    expect(screen.getByRole("columnheader", { name: "安全掃描" })).toBeInTheDocument();
    expect(within(row(4)).getByText("未通過")).toBeInTheDocument();
    expect(within(row(3)).getByText("通過")).toBeInTheDocument();
    expect(within(row(2)).getByText("未掃描")).toBeInTheDocument();
    expect(within(row(1)).getByText("不適用")).toBeInTheDocument();
  });

  it("發布到正式環境：有測試版本時可按，開啟申請發布對話框（GET preview）", async () => {
    const api = mockApi({
      ...routes(),
      "GET /api/v1/applications/a-1/releases/preview": () => ok(makePreview()),
    });
    await renderVersions();
    const button = screen.getByRole("button", { name: "發布到正式環境" });
    expect(button).toBeEnabled();
    await userEvent.setup().click(button);
    expect(await screen.findByRole("dialog", { name: "申請發布" })).toBeInTheDocument();
    const preview = api.calls.find((c) => c.key === "GET /api/v1/applications/a-1/releases/preview");
    expect(preview?.url.searchParams.get("version_id")).toBe("v-2");
    expect(api.calls.some((c) => c.method === "POST")).toBe(false);
  });

  it("沒有測試版本：發布到正式環境 disabled 並說明", async () => {
    mockApi(routes());
    await renderVersions({ test_version_id: null, test_version: null });
    expect(screen.getByRole("button", { name: "發布到正式環境" })).toBeDisabled();
    expect(screen.getByText("先部署一個版本到測試環境才能申請發布")).toBeInTheDocument();
  });

  it("版本列表顯示變更類型", async () => {
    mockApi({
      "GET /api/v1/applications/a-1/versions": () =>
        ok([makeVersion({ id: "v-3", version: 3, change_class: "destructive" }), makeVersion()], page(2)),
    });
    await renderVersions();
    expect(screen.getByRole("columnheader", { name: "變更類型" })).toBeInTheDocument();
    expect(screen.getByText("破壞性變更")).toBeInTheDocument();
  });
});

describe("版本頁：兩版比較", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  it("勾選兩個版本才能比較；以版本號小的為 from，顯示服務檔案差異與 DSL 差異", async () => {
    const api = mockApi({
      ...routes(),
      "GET /api/v1/applications/a-1/versions/compare": () => ok(compareData),
    });
    const u = userEvent.setup();
    const { row } = await renderVersions();
    const compare = screen.getByRole("button", { name: "比較所選版本" });
    expect(compare).toBeDisabled();

    // 故意先勾新的再勾舊的：from 仍是較舊的 v1
    await u.click(within(row(3)).getByRole("checkbox", { name: "選取 v3 比較" }));
    expect(compare).toBeDisabled();
    await u.click(within(row(1)).getByRole("checkbox", { name: "選取 v1 比較" }));
    expect(compare).toBeEnabled();
    await u.click(compare);

    const call = api.calls.find((c) => c.key === "GET /api/v1/applications/a-1/versions/compare")!;
    expect(call.url.searchParams.get("from")).toBe("v-1");
    expect(call.url.searchParams.get("to")).toBe("v-3");

    const panel = await screen.findByRole("region", { name: "版本比較" });
    expect(panel).toHaveTextContent("v1 → v3 的差異");

    const service = within(panel).getByRole("region", { name: "服務：leave_api" });
    expect(service).toHaveTextContent("有變更");
    expect(service).toHaveTextContent(`sha256:${"a".repeat(12)} → sha256:${"b".repeat(12)}`);
    const file = within(service).getByRole("region", { name: "檔案差異：leave_api/app/main.py" });
    expect(file).toHaveTextContent("修改");
    expect(within(file).getByText("+new_line = 2")).toHaveClass("text-ok");
    expect(within(file).getByText("-old_line = 1")).toHaveClass("text-bad");
    expect(within(service).getByRole("region", { name: "檔案差異：leave_api/data.bin" })).toHaveTextContent(
      "檔案太大，只列出狀態。",
    );
    expect(within(panel).getByRole("region", { name: "服務：leave_page" })).toHaveTextContent("兩版的程式碼相同。");

    const dsl = within(panel).getByRole("table", { name: "DSL 差異" });
    expect(dsl).toHaveTextContent("$.entities[0].fields[2].label");
    expect(dsl).toHaveTextContent('"天數"');
    expect(dsl).toHaveTextContent('"請假天數"');
    expect(dsl).toHaveTextContent('{"name":"report"}');

    await u.click(within(panel).getAllByRole("button", { name: "關閉" })[0]!);
    expect(screen.queryByRole("region", { name: "版本比較" })).not.toBeInTheDocument();
  });

  it("比較失敗顯示錯誤說明", async () => {
    mockApi({
      ...routes(),
      "GET /api/v1/applications/a-1/versions/compare": () => fail(503, "GIT_NOT_CONFIGURED", "尚未設定 Gitea，無法比較程式碼"),
    });
    const u = userEvent.setup();
    const { row } = await renderVersions();
    await u.click(within(row(1)).getByRole("checkbox", { name: "選取 v1 比較" }));
    await u.click(within(row(2)).getByRole("checkbox", { name: "選取 v2 比較" }));
    await u.click(screen.getByRole("button", { name: "比較所選版本" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("尚未設定 Gitea");
  });
});

describe("版本頁：回復", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  it("沒有管理權限（can_manage=false）：看不到回復按鈕", async () => {
    mockApi(routes());
    await renderVersions({ can_manage: false });
    expect(screen.queryByRole("button", { name: /回復到這一版/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /部署到測試環境/ })).not.toBeInTheDocument();
  });

  it("只有比目前測試版本舊的版本有回復按鈕；按下先二次確認，取消不送出", async () => {
    const api = mockApi(routes());
    const u = userEvent.setup();
    const { row } = await renderVersions();
    expect(within(row(2)).queryByRole("button", { name: /回復到這一版/ })).not.toBeInTheDocument();
    expect(within(row(3)).queryByRole("button", { name: /回復到這一版/ })).not.toBeInTheDocument();

    await u.click(within(row(1)).getByRole("button", { name: "回復到這一版 v1" }));
    const confirm = screen.getByRole("group", { name: "確認部署" });
    expect(confirm).toHaveTextContent("確定把測試環境切回 v1？資料不會變動。");
    await u.click(within(confirm).getByRole("button", { name: "取消" }));
    expect(screen.queryByRole("group", { name: "確認部署" })).not.toBeInTheDocument();
    expect(api.calls.some((c) => c.method === "POST")).toBe(false);
  });

  it("確認後呼叫 rollback 端點（不是一般部署），輪詢到完成並通知上層重新載入", async () => {
    const statuses: DeploymentDetail["status"][] = ["running", "succeeded"];
    let polls = 0;
    const api = mockApi({
      ...routes(),
      "POST /api/v1/applications/a-1/environments/test/rollback": () =>
        ok(makeDeployment({ id: "dep-rb", app_version_id: "v-1", version: 1, status: "queued", rollback_from: "v-2" }), {}, 202),
      "GET /api/v1/deployments/dep-rb": () => ok(makeDetail({ status: statuses[Math.min(polls++, 1)]! })),
    });
    const onDeployed = vi.fn();
    render(<ApplicationVersions application={makeApplication()} onDeployed={onDeployed} pollIntervalMs={10} />);
    const table = await screen.findByRole("table", { name: "版本列表" });
    const u = userEvent.setup();

    await u.click(within(table).getByRole("button", { name: "回復到這一版 v1" }));
    await u.click(screen.getByRole("button", { name: "確認" }));

    const post = api.calls.find((c) => c.method === "POST")!;
    expect(post.key).toBe("POST /api/v1/applications/a-1/environments/test/rollback");
    expect(JSON.parse(post.body!)).toEqual({ app_version_id: "v-1" });
    expect(api.calls.some((c) => c.key === "POST /api/v1/applications/a-1/deployments")).toBe(false);

    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("v1 已部署到測試環境"));
    expect(onDeployed).toHaveBeenCalledTimes(1);
  });

  it("有部署進行中（409）：顯示後端說明", async () => {
    mockApi({
      ...routes(),
      "POST /api/v1/applications/a-1/environments/test/rollback": () =>
        fail(409, "DEPLOYMENT_IN_PROGRESS", "已有部署進行中，請稍後再試"),
    });
    const u = userEvent.setup();
    const { row } = await renderVersions();
    await u.click(within(row(1)).getByRole("button", { name: "回復到這一版 v1" }));
    await u.click(screen.getByRole("button", { name: "確認" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("已有部署進行中");
  });

  it("等待憑證：顯示說明與憑證設定連結", async () => {
    mockApi({
      ...routes(),
      "POST /api/v1/applications/a-1/deployments": () =>
        ok(makeDeployment({ id: "dep-w", app_version_id: "v-3", version: 3, status: "queued" }), {}, 202),
      "GET /api/v1/deployments/dep-w": () =>
        ok(
          makeDetail({
            id: "dep-w",
            status: "waiting_secrets",
            log: [
              { at: "2026-12-21T03:00:00Z", level: "warning", event: "waiting_secrets", message: "缺少憑證 SMTP_PASSWORD", missing_secrets: ["SMTP_PASSWORD"] },
            ],
          }),
        ),
    });
    const u = userEvent.setup();
    const { row } = await renderVersions();
    await u.click(within(row(3)).getByRole("button", { name: /部署到測試環境/ }));
    await u.click(screen.getByRole("button", { name: "確認" }));
    const status = await screen.findByText(/等待應用憑證/);
    expect(status).toHaveTextContent("缺少憑證 SMTP_PASSWORD");
    expect(within(status).getByRole("link", { name: "前往憑證設定" })).toHaveAttribute(
      "href",
      "/projects/p-1/application?tab=secrets",
    );
  });
});

describe("版本頁：五種標記與連結（P5-f #78）", () => {
  const marked = [
    makeVersion({
      id: "v-3",
      version: 3,
      scan_status: "failed",
      qa_status: "passed",
      change_class: "code",
      latest_release: { id: "r-9", status: "deployed", change_class: "code", decided_at: "2026-12-25T03:00:00Z" },
      environments: ["test", "production"],
    }),
    makeVersion({ id: "v-2", version: 2, scan_status: "not_applicable", qa_status: "not_run", environments: ["production"] }),
    makeVersion({
      id: "v-1",
      version: 1,
      latest_release: { id: "r-1", status: "pending", change_class: "dsl_only", decided_at: null },
    }),
  ];

  it("每版顯示掃描、QA、變更類型、發布申請狀態與所在環境", async () => {
    mockApi({ "GET /api/v1/applications/a-1/versions": () => ok(marked, page(3)) });
    const { row } = await renderVersions();
    for (const name of ["安全掃描", "QA", "變更類型", "發布申請", "環境"]) {
      expect(screen.getByRole("columnheader", { name })).toBeInTheDocument();
    }
    const three = within(row(3));
    expect(three.getByText("未通過")).toBeInTheDocument(); // 掃描
    expect(within(three.getByRole("link", { name: "查看 v3 的 QA 執行" })).getByText("通過")).toBeInTheDocument();
    expect(three.getByText("程式碼服務")).toBeInTheDocument(); // 變更類型
    expect(within(three.getByRole("link", { name: "查看 v3 的發布申請" })).getByText("已部署")).toHaveAttribute(
      "data-tone",
      "ok",
    );
    expect(three.getByText("測試")).toBeInTheDocument();
    expect(three.getByText("正式")).toHaveAttribute("data-tone", "ok");
    expect(within(row(2)).queryByText("測試")).not.toBeInTheDocument();
    expect(within(row(2)).getByText("正式")).toBeInTheDocument();
    expect(within(row(1)).getByText("待 owner 核准")).toHaveAttribute("data-tone", "warn");
  });

  it("掃描連到專案的程式碼服務（建置 findings）、QA 連到應用的測試分頁、發布申請連到申請明細", async () => {
    mockApi({ "GET /api/v1/applications/a-1/versions": () => ok(marked, page(3)) });
    const { row } = await renderVersions();
    const three = within(row(3));
    expect(three.getByRole("link", { name: "查看 v3 的掃描結果" })).toHaveAttribute("href", "/projects/p-1/application");
    expect(three.getByRole("link", { name: "查看 v3 的 QA 執行" })).toHaveAttribute("href", "/applications/a-1?tab=tests");
    expect(three.getByRole("link", { name: "查看 v3 的發布申請" })).toHaveAttribute("href", "/applications/releases/r-9");
    // 不適用的掃描、未執行的 QA、沒申請過發布：沒有連結
    const two = within(row(2));
    expect(two.queryByRole("link", { name: /掃描結果|QA 執行|發布申請/ })).not.toBeInTheDocument();
  });
});
