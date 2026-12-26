import type { Build, BuildDiff, BuildLog, BuildSummary, CodeService } from "@jb-one/shared-types";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { jsonResponse } from "@/test/helpers";
import { makeBuild, makeCheck, makeService, makeSummary } from "@/test/code-service-fixtures";
import { clientOptions, errorBody, ok } from "@/test/project-fixtures";
import { CodeServicesTab } from "./code-services-tab";

interface World {
  services: CodeService[];
  builds: BuildSummary[];
  /** GET /builds/{id} 依序回應；用完後固定回最後一筆。 */
  buildResponses: Record<string, Build[]>;
  log?: BuildLog;
  diff?: BuildDiff;
  calls: { method: string; path: string; body: unknown }[];
  failNext?: { status: number; code: string; message: string };
  created?: Build;
  commentResult?: unknown;
  retried?: Build;
}

function fakeBackend(world: World) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input)).pathname;
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(init.body as string) : undefined;
    world.calls.push({ method, path, body });

    if (world.failNext && method !== "GET") {
      const { status, code, message } = world.failNext;
      world.failNext = undefined;
      return jsonResponse(errorBody(code, message), status);
    }
    if (path === "/api/v1/applications/a-1/services") return jsonResponse(ok(world.services));
    if (/^\/api\/v1\/services\/[^/]+\/builds$/.test(path) && method === "GET") return jsonResponse(ok(world.builds));
    if (/^\/api\/v1\/services\/[^/]+\/builds$/.test(path) && method === "POST") {
      return jsonResponse(ok(world.created), 202);
    }
    if (/^\/api\/v1\/services\/[^/]+\/pull-requests\/\d+\/comments$/.test(path) && method === "POST") {
      return jsonResponse(ok(world.commentResult), 202);
    }
    const retry = /^\/api\/v1\/builds\/([^/]+)\/retry$/.exec(path);
    if (retry && method === "POST") return jsonResponse(ok(world.retried), 202);
    const log = /^\/api\/v1\/builds\/([^/]+)\/log$/.exec(path);
    if (log) return jsonResponse(ok(world.log));
    const diff = /^\/api\/v1\/builds\/([^/]+)\/diff$/.exec(path);
    if (diff) return jsonResponse(ok(world.diff));
    const one = /^\/api\/v1\/builds\/([^/]+)$/.exec(path);
    if (one && method === "GET") {
      const queue = world.buildResponses[one[1]!];
      if (!queue) return jsonResponse(errorBody("NOT_FOUND", "找不到建置"), 404);
      const next = queue.length > 1 ? queue.shift()! : queue[0]!;
      return jsonResponse(ok(next));
    }
    return jsonResponse(errorBody("NOT_FOUND", "找不到請求的資源"), 404);
  }) as unknown as typeof fetch;
}

const failedBuild = makeBuild({
  id: "b-2",
  status: "failed",
  error_message: "ruff 檢查未通過",
  failed_checks: ["ruff"],
  checks: [
    makeCheck({ name: "build", label: "Docker 建置", status: "passed", summary: "映像建置完成" }),
    makeCheck({
      name: "ruff",
      label: "Ruff 檢查",
      status: "failed",
      summary: "2 個問題",
      details: ["app/main.py:3: F401 unused import", "app/main.py:9: E501 line too long"],
    }),
    makeCheck({ name: "mypy", label: "型別檢查", status: "skipped", summary: "前一步失敗，略過" }),
  ],
});

const newWorld = (overrides: Partial<World> = {}): World => ({
  services: [
    makeService(),
    makeService({
      id: "s-2",
      name: "leave_web",
      kind: "page",
      purpose: null,
      current_build: null,
    }),
  ],
  builds: [makeSummary({ id: "b-2", status: "failed", attempt: 2 }), makeSummary({ id: "b-1" })],
  buildResponses: { "b-1": [makeBuild()], "b-2": [failedBuild] },
  log: { build_id: "b-1", available: true, content: "Step 1/5 : FROM python\nok", size: 24, truncated: false },
  diff: {
    build_id: "b-1",
    source: "pull_request",
    pr_number: 3,
    base: "main",
    head: "feature/x",
    files_changed: 1,
    diff: "diff --git a/app/main.py b/app/main.py\n--- a/app/main.py\n+++ b/app/main.py\n@@ -1 +1 @@\n-old\n+new\n",
    truncated: false,
  },
  calls: [],
  ...overrides,
});

const renderTab = (world: World) =>
  render(<CodeServicesTab applicationId="a-1" clientOptions={clientOptions(fakeBackend(world))} />);

async function openService(user: ReturnType<typeof userEvent.setup>, name = "leave_api") {
  await user.click(await screen.findByRole("button", { name }));
}

afterEach(() => {
  vi.useRealTimers();
});

describe("CodeServicesTab", () => {
  it("顯示服務列表：名稱、種類、用途、最新建置狀態、分支@commit", async () => {
    renderTab(newWorld());
    const region = await screen.findByRole("region", { name: /程式碼服務/ });
    const rows = within(region).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(2);
    expect(within(rows[0]!).getByRole("button", { name: "leave_api" })).toBeInTheDocument();
    expect(within(rows[0]!).getByText("api")).toBeInTheDocument();
    expect(within(rows[0]!).getByText("請假申請 API")).toBeInTheDocument();
    expect(within(rows[0]!).getByText("通過")).toBeInTheDocument();
    expect(within(rows[0]!).getByText("main@abcdef1")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("page")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("尚未建置")).toBeInTheDocument();
  });

  it("沒有服務時顯示空狀態", async () => {
    renderTab(newWorld({ services: [] }));
    expect(await screen.findByText(/jb-one\.manifest\.json 還沒有服務/)).toBeInTheDocument();
    expect(screen.getByText(/AI 產生程式碼服務後會出現在這裡/)).toBeInTheDocument();
  });

  it("選服務後顯示建置列表（狀態、來源、分支、commit、第幾次、耗時）", async () => {
    const user = userEvent.setup();
    const world = newWorld();
    renderTab(world);
    await openService(user);

    const region = await screen.findByRole("region", { name: /建置紀錄/ });
    const rows = await within(region).findAllByRole("row");
    expect(rows).toHaveLength(3);
    expect(within(rows[1]!).getByText("失敗")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("AI 任務")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("abcdef1")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("2")).toBeInTheDocument();
    expect(within(rows[2]!).getByText("12.5 秒")).toBeInTheDocument();
    expect(world.calls.some((c) => c.path === "/api/v1/services/s-1/builds" && c.method === "GET")).toBe(true);
  });

  it("建置詳情逐項顯示檢查結果與 details", async () => {
    const user = userEvent.setup();
    renderTab(newWorld());
    await openService(user);
    await user.click(await screen.findByRole("button", { name: "開啟建置 abcdef1 第 2 次" }));

    const checks = await screen.findByRole("list", { name: "檢查結果" });
    const items = within(checks).getAllByRole("listitem");
    expect(items).toHaveLength(3);
    expect(within(items[0]!).getByText("Docker 建置")).toBeInTheDocument();
    expect(within(items[0]!).getByText("通過")).toBeInTheDocument();
    expect(within(items[1]!).getByText("未通過")).toBeInTheDocument();
    expect(within(items[1]!).getByText(/F401 unused import/)).toBeInTheDocument();
    expect(within(items[2]!).getByText("略過")).toBeInTheDocument();
    expect(screen.getByText("ruff 檢查未通過")).toBeInTheDocument();
    expect(screen.getByText("sha256:deadbeef")).toBeInTheDocument();
  });

  it("日誌分頁顯示內容；truncated 說明只顯示最後一段", async () => {
    const user = userEvent.setup();
    const world = newWorld({
      log: { build_id: "b-1", available: true, content: "line A\nline B", size: 9999, truncated: true },
    });
    renderTab(world);
    await openService(user);
    await user.click(await screen.findByRole("button", { name: "開啟建置 abcdef1 第 1 次" }));
    await user.click(await screen.findByRole("tab", { name: "日誌" }));
    const pre = await screen.findByLabelText("建置日誌");
    expect(pre).toHaveTextContent("line A");
    expect(screen.getByText("只顯示最後一段")).toBeInTheDocument();
  });

  it("日誌不存在時顯示「還沒有日誌」", async () => {
    const user = userEvent.setup();
    renderTab(newWorld({ log: { build_id: "b-1", available: false, content: "", size: 0, truncated: false } }));
    await openService(user);
    await user.click(await screen.findByRole("button", { name: "開啟建置 abcdef1 第 1 次" }));
    await user.click(await screen.findByRole("tab", { name: "日誌" }));
    expect(await screen.findByText("還沒有日誌")).toBeInTheDocument();
  });

  it("程式碼差異分頁呈現 diff", async () => {
    const user = userEvent.setup();
    renderTab(newWorld());
    await openService(user);
    await user.click(await screen.findByRole("button", { name: "開啟建置 abcdef1 第 1 次" }));
    await user.click(await screen.findByRole("tab", { name: "程式碼差異" }));
    const viewer = await screen.findByTestId("diff-viewer");
    expect(within(viewer).getByRole("region", { name: "差異：app/main.py" })).toBeInTheDocument();
    expect(within(viewer).getByText("+new")).toBeInTheDocument();
    expect(within(viewer).getByText(/PR #3 對 main/)).toBeInTheDocument();
  });

  it("can_manage=false：看不到「開始建置」與「重試」", async () => {
    const user = userEvent.setup();
    const world = newWorld({
      services: [makeService({ can_manage: false })],
      buildResponses: { "b-1": [makeBuild({ can_manage: false })], "b-2": [{ ...failedBuild, can_manage: false }] },
    });
    renderTab(world);
    await openService(user);
    await user.click(await screen.findByRole("button", { name: "開啟建置 abcdef1 第 2 次" }));
    await screen.findByRole("list", { name: "檢查結果" });
    expect(screen.queryByRole("button", { name: "開始建置" })).not.toBeInTheDocument();
    expect(screen.queryByLabelText("分支")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "重試" })).not.toBeInTheDocument();
  });

  it("can_manage 但建置沒有失敗：不顯示「重試」", async () => {
    const user = userEvent.setup();
    renderTab(newWorld());
    await openService(user);
    await user.click(await screen.findByRole("button", { name: "開啟建置 abcdef1 第 1 次" }));
    await screen.findByRole("list", { name: "檢查結果" });
    expect(screen.queryByRole("button", { name: "重試" })).not.toBeInTheDocument();
  });

  it("手動建置送出 {branch} 並把新建置放進列表、開啟詳情", async () => {
    const user = userEvent.setup();
    const created = makeBuild({
      id: "b-9",
      status: "queued",
      git_branch: "feature/report",
      git_commit: "9999999aaaa",
      trigger: "manual",
      checks: [],
    });
    const world = newWorld({ created, buildResponses: { "b-1": [makeBuild()], "b-2": [failedBuild], "b-9": [created] } });
    renderTab(world);
    await openService(user);
    await screen.findByRole("region", { name: /建置紀錄/ });
    await user.type(screen.getByLabelText("分支"), "feature/report");
    await user.click(screen.getByRole("button", { name: "開始建置" }));

    const post = world.calls.find((c) => c.method === "POST");
    expect(post).toEqual({ method: "POST", path: "/api/v1/services/s-1/builds", body: { branch: "feature/report" } });
    const detail = await screen.findByRole("region", { name: "建置詳情" });
    expect(await within(detail).findByText("排隊中")).toBeInTheDocument();
    const list = screen.getByRole("region", { name: /建置紀錄/ });
    expect(within(list).getAllByRole("row")).toHaveLength(4);
    expect(within(list).getByText("9999999")).toBeInTheDocument();
  });

  it("分支空白不送出請求", async () => {
    const user = userEvent.setup();
    const world = newWorld();
    renderTab(world);
    await openService(user);
    await screen.findByRole("region", { name: /建置紀錄/ });
    await user.click(screen.getByRole("button", { name: "開始建置" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("請輸入要建置的分支");
    expect(world.calls.some((c) => c.method === "POST")).toBe(false);
  });

  it("失敗建置按「重試」會 POST retry 並切到新建置", async () => {
    const user = userEvent.setup();
    const retried = makeBuild({ id: "b-3", status: "queued", attempt: 3, retry_of: "b-2", checks: [] });
    const world = newWorld({
      retried,
      buildResponses: { "b-1": [makeBuild()], "b-2": [failedBuild], "b-3": [retried] },
    });
    renderTab(world);
    await openService(user);
    await user.click(await screen.findByRole("button", { name: "開啟建置 abcdef1 第 2 次" }));
    await user.click(await screen.findByRole("button", { name: "重試" }));

    await waitFor(() =>
      expect(world.calls).toContainEqual({ method: "POST", path: "/api/v1/builds/b-2/retry", body: undefined }),
    );
    const detail = screen.getByRole("region", { name: "建置詳情" });
    expect(await within(detail).findByText("排隊中")).toBeInTheDocument();
    expect(world.calls.some((c) => c.method === "GET" && c.path === "/api/v1/builds/b-3")).toBe(true);
    expect(within(detail).queryByRole("button", { name: "重試" })).not.toBeInTheDocument();
  });

  it("後端 403 顯示 message（手動建置）", async () => {
    const user = userEvent.setup();
    const world = newWorld({ failNext: { status: 403, code: "FORBIDDEN", message: "沒有建置這個服務的權限" } });
    renderTab(world);
    await openService(user);
    await screen.findByRole("region", { name: /建置紀錄/ });
    await user.type(screen.getByLabelText("分支"), "main");
    await user.click(screen.getByRole("button", { name: "開始建置" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("沒有建置這個服務的權限");
  });

  it("後端 422 顯示 message（手動建置）", async () => {
    const user = userEvent.setup();
    const world = newWorld({ failNext: { status: 422, code: "VALIDATION_ERROR", message: "分支名稱不合法" } });
    renderTab(world);
    await openService(user);
    await screen.findByRole("region", { name: /建置紀錄/ });
    await user.type(screen.getByLabelText("分支"), "bad..name");
    await user.click(screen.getByRole("button", { name: "開始建置" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("分支名稱不合法");
  });

  it("重試遇到 409 顯示 message", async () => {
    const user = userEvent.setup();
    const world = newWorld({ failNext: { status: 409, code: "CONFLICT", message: "只有失敗的建置可以重試" } });
    renderTab(world);
    await openService(user);
    await user.click(await screen.findByRole("button", { name: "開啟建置 abcdef1 第 2 次" }));
    await user.click(await screen.findByRole("button", { name: "重試" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("只有失敗的建置可以重試");
  });

  it("進行中的建置每 3 秒輪詢，結束後停止", async () => {
    const user = userEvent.setup();
    const building = makeBuild({ id: "b-1", status: "building", checks: [] });
    const world = newWorld({ buildResponses: { "b-1": [building, building, makeBuild({ id: "b-1", status: "passed" })] } });
    renderTab(world);
    await openService(user);
    await user.click(await screen.findByRole("button", { name: "開啟建置 abcdef1 第 1 次" }));
    const detail = await screen.findByRole("region", { name: "建置詳情" });
    expect(await within(detail).findByText("建置中")).toBeInTheDocument();

    const polls = () => world.calls.filter((c) => c.method === "GET" && c.path === "/api/v1/builds/b-1").length;
    expect(polls()).toBe(1);
    await waitFor(() => expect(within(detail).queryByText("建置中")).not.toBeInTheDocument(), { timeout: 9000 });
    expect(within(detail).getAllByText("通過").length).toBeGreaterThan(0);
    const finished = polls();
    expect(finished).toBeGreaterThanOrEqual(3);
    await new Promise((resolve) => setTimeout(resolve, 3300));
    expect(polls()).toBe(finished);
  }, 20000);

  describe("PR 留意見（#55）", () => {
    const prBuild = (over: Partial<Build> = {}) =>
      makeBuild({ id: "b-3", pr_number: 7, task_id: "t-1", ...over });
    const prWorld = (build: Build) =>
      newWorld({
        builds: [makeSummary({ id: "b-3", pr_number: 7, task_id: "t-1" })],
        buildResponses: { "b-3": [build] },
        commentResult: {
          service_id: "s-1",
          pr_number: 7,
          task_id: "t-1-backend",
          stage: "backend",
          revision_id: "r-1",
          gitea_comment_id: 11,
          task_status: "queued",
        },
      });

    async function openBuild(user: ReturnType<typeof userEvent.setup>) {
      await openService(user);
      await user.click(await screen.findByRole("button", { name: /開啟建置/ }));
    }

    it("送出意見呼叫 POST /services/{id}/pull-requests/{number}/comments，成功後顯示「已交給 Agent 重跑」", async () => {
      const user = userEvent.setup();
      const world = prWorld(prBuild());
      renderTab(world);
      await openBuild(user);
      await user.type(await screen.findByLabelText("對 PR #7 留意見"), "請加上部門小計");
      await user.click(screen.getByRole("button", { name: "送出意見" }));

      expect(await screen.findByText("已交給 Agent 重跑")).toBeInTheDocument();
      const call = world.calls.find((c) => c.method === "POST" && c.path.endsWith("/comments"));
      expect(call).toEqual({
        method: "POST",
        path: "/api/v1/services/s-1/pull-requests/7/comments",
        body: { body: "請加上部門小計" },
      });
      expect(screen.getByLabelText("對 PR #7 留意見")).toHaveValue("");
    });

    it("空白意見不送出；後端回 409 時顯示錯誤、不顯示已交給 Agent", async () => {
      const user = userEvent.setup();
      const world = prWorld(prBuild());
      renderTab(world);
      await openBuild(user);
      await screen.findByLabelText("對 PR #7 留意見");
      await user.click(screen.getByRole("button", { name: "送出意見" }));
      expect(await screen.findByText("請輸入意見內容。")).toBeInTheDocument();
      expect(world.calls.some((c) => c.path.endsWith("/comments"))).toBe(false);

      world.failNext = { status: 409, code: "CONFLICT", message: "任務正在執行" };
      await user.type(screen.getByLabelText("對 PR #7 留意見"), "再試一次");
      await user.click(screen.getByRole("button", { name: "送出意見" }));
      expect(await screen.findByText("任務正在執行")).toBeInTheDocument();
      expect(screen.queryByText("已交給 Agent 重跑")).not.toBeInTheDocument();
    });

    it("沒有管理權限（can_manage=false）時不顯示輸入框", async () => {
      const user = userEvent.setup();
      renderTab(prWorld(prBuild({ can_manage: false })));
      await openBuild(user);
      await screen.findByRole("tablist", { name: "建置詳情" });
      expect(screen.queryByLabelText("對 PR #7 留意見")).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "送出意見" })).not.toBeInTheDocument();
    });

    it("不是 AI 任務開的 PR（沒有 task_id）或沒有 PR 時不顯示", async () => {
      const user = userEvent.setup();
      renderTab(prWorld(prBuild({ task_id: null })));
      await openBuild(user);
      await screen.findByRole("tablist", { name: "建置詳情" });
      expect(screen.queryByLabelText("對 PR #7 留意見")).not.toBeInTheDocument();
    });
  });

  it("從工作區連結進來（initialServiceId、initialBuildId）直接選到服務與建置詳情", async () => {
    const world = newWorld();
    render(
      <CodeServicesTab
        applicationId="a-1"
        clientOptions={clientOptions(fakeBackend(world))}
        initialServiceId="s-1"
        initialBuildId="b-2"
      />,
    );
    expect(await screen.findByRole("region", { name: /建置詳情/ })).toBeInTheDocument();
    expect(await screen.findByText("ruff 檢查未通過")).toBeInTheDocument();
    expect(await screen.findByRole("region", { name: /建置紀錄/ })).toBeInTheDocument();
  });
});
