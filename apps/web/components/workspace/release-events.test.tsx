import { act, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { fakeEventSources, sse } from "@/test/event-source";
import { clientOptions } from "@/test/project-fixtures";
import { fakeBackend, newWorld, type World } from "@/test/workspace-backend";
import { makeMessage, makeTask } from "@/test/workspace-fixtures";
import { Workspace, type TaskViewer } from "./workspace";

vi.mock("next/navigation", () => ({ usePathname: () => "/projects/p-1/workspace" }));

let permissions: string[] = [];
vi.mock("@/components/auth/auth-provider", () => ({
  useAuth: () => ({ status: "authenticated", me: { permissions }, signOut: async () => {} }),
}));

const OWNER: TaskViewer = { id: "u-1", permissions: [] };
const T = "t-rel";
const DEPLOY = `${T}-deployment`;

/** 程式碼階段都做完，部署階段執行中。 */
const deployingTask = () =>
  makeTask(
    { id: T, status: "running", result: { contract_status: "confirmed" } },
    { status: "succeeded" },
    {
      architecture: { status: "succeeded" },
      database: { status: "succeeded" },
      backend: { status: "succeeded" },
      frontend: { status: "succeeded" },
      build: { status: "succeeded" },
      deployment: { status: "running" },
    },
  );

function setup(task = deployingTask(), world: World = newWorld()) {
  world.messages["c-1"] = [makeMessage({ id: "m-1", task_id: T })];
  world.tasks[T] = task;
  const sources = fakeEventSources();
  render(
    <Workspace
      projectId="p-1"
      viewer={OWNER}
      clientOptions={{ ...clientOptions(fakeBackend(world)), eventSource: sources.factory }}
    />,
  );
  return { world, sources };
}

async function connected(sources: ReturnType<typeof fakeEventSources>) {
  await waitFor(() => expect(sources.instances).toHaveLength(1));
  return sources.latest()!;
}

const stage = (name: string) => screen.getByTestId(`code-stage-${name}`);

const waitingStatus = {
  task_id: DEPLOY,
  parent_task_id: T,
  conversation_id: "c-1",
  stage: "deployment",
  status: "waiting_user" as const,
  error: null,
  waiting_reason: "secrets",
  missing_secrets: ["SMTP_PASSWORD", "LDAP_BIND_PASSWORD"],
};

describe("工作區：部署與合併事件（P4-g 第二部分）", () => {
  beforeEach(() => {
    permissions = [];
  });

  it("pr.merged：部署階段列出已合併的 PR，後端階段的 PR 連結標示已合併", async () => {
    const { sources } = setup();
    const source = await connected(sources);
    await screen.findByTestId("code-stages");

    act(() =>
      source.emit(
        sse(
          "pr.opened",
          {
            task_id: `${T}-backend`,
            parent_task_id: T,
            stage: "backend",
            service: "leave_api",
            pr_number: 3,
            pr_url: "http://gitea.local/acme/leave/pulls/3",
            branch: "ai/leave_api",
          },
          `${T}-backend`,
        ),
      ),
    );
    await within(stage("backend")).findByRole("link", { name: "PR #3（leave_api）" });

    act(() =>
      source.emit(
        sse(
          "pr.merged",
          {
            task_id: DEPLOY,
            parent_task_id: T,
            stage: "deployment",
            service: "leave_api",
            pr_number: 3,
            pr_url: "http://gitea.local/acme/leave/pulls/3",
            merge_commit: "abcdef1234567",
          },
          DEPLOY,
        ),
      ),
    );
    expect(await within(stage("backend")).findByRole("link", { name: "PR #3（leave_api）已合併" })).toBeInTheDocument();
    expect(within(stage("deployment")).getByRole("link", { name: "PR #3（leave_api）已合併" })).toHaveAttribute(
      "href",
      "http://gitea.local/acme/leave/pulls/3",
    );
  });

  it("deploy.completed：出現「部署完成」通知，列出版本與服務", async () => {
    const { sources } = setup();
    const source = await connected(sources);
    await screen.findByTestId("code-stages");
    expect(screen.queryByTestId("code-notices")).not.toBeInTheDocument();

    act(() =>
      source.emit(
        sse(
          "deploy.completed",
          {
            deployment_id: "dep-1",
            application_id: "a-1",
            app_version_id: "v-3",
            version: 3,
            rollback_from: null,
            services: ["leave_api", "leave_page"],
          },
          DEPLOY,
        ),
      ),
    );
    const notices = await screen.findByTestId("code-notices");
    expect(notices).toHaveTextContent("部署完成");
    expect(notices).toHaveTextContent("v3 已部署到測試環境（服務：leave_api、leave_page）");
    expect(within(notices).getByRole("status")).toHaveAttribute("data-tone", "ok");
  });

  it("deploy.rolled_back：出現退回通知（退回成功是警告、退回也失敗是錯誤）", async () => {
    const { sources } = setup();
    const source = await connected(sources);
    await screen.findByTestId("code-stages");
    const rolledBack = (result: string, deploymentId: string) =>
      sse(
        "deploy.rolled_back",
        {
          application_id: "a-1",
          failed_deployment_id: "dep-bad",
          deployment_id: deploymentId,
          from_version: 4,
          to_version: 3,
          to_app_version_id: "v-3",
          result,
          reason: "服務 leave_api 健康檢查失敗",
          error_code: "SERVICE_HEALTH_CHECK_FAILED",
        },
        DEPLOY,
      );

    act(() => source.emit(rolledBack("succeeded", "dep-rb")));
    const notices = await screen.findByTestId("code-notices");
    expect(notices).toHaveTextContent("已自動退回上一版");
    expect(notices).toHaveTextContent("v4 的服務沒有正常啟動，平台已退回 v3：服務 leave_api 健康檢查失敗");
    expect(within(notices).getByRole("status")).toHaveAttribute("data-tone", "warn");

    act(() => source.emit(rolledBack("failed", "dep-rb2")));
    await waitFor(() => expect(within(notices).getAllByRole("status")).toHaveLength(2));
    expect(notices).toHaveTextContent("退回 v3 也失敗");
  });

  it("手動部署（task_id 為 null）的 deploy.completed 不進工單", async () => {
    const { sources } = setup();
    const source = await connected(sources);
    await screen.findByTestId("code-stages");
    const manual = {
      ...sse("deploy.completed", {
        deployment_id: "dep-9",
        application_id: "a-1",
        app_version_id: "v-9",
        version: 9,
        rollback_from: null,
        services: [],
      }),
      task_id: null,
    };
    act(() => source.emit(manual as { event_type: string }));
    expect(screen.queryByTestId("code-notices")).not.toBeInTheDocument();
  });

  it("等待憑證：階段顯示「等待憑證」與缺少的名稱，沒有權限時請通知 IT Admin", async () => {
    const { sources } = setup();
    const source = await connected(sources);
    await screen.findByTestId("code-stages");

    act(() => source.emit(sse("task.status", waitingStatus, DEPLOY)));
    await waitFor(() => expect(within(stage("deployment")).getByText("等待憑證")).toBeInTheDocument());
    expect(screen.getByTestId("code-stage-secrets")).toHaveTextContent("缺少憑證：SMTP_PASSWORD、LDAP_BIND_PASSWORD");
    expect(within(stage("deployment")).queryByRole("link", { name: "前往憑證設定" })).not.toBeInTheDocument();
    expect(screen.getByTestId("code-stage-secrets")).toHaveTextContent("請通知 IT Admin 設定");
    expect(screen.getByTestId("code-notices")).toHaveTextContent("測試環境部署缺少應用憑證：SMTP_PASSWORD、LDAP_BIND_PASSWORD");
  });

  it("等待憑證：有 app_secrets.manage 的人看得到連到憑證頁的連結；補齊後恢復執行，通知消失", async () => {
    permissions = ["app_secrets.manage"];
    const { sources } = setup();
    const source = await connected(sources);
    await screen.findByTestId("code-stages");

    act(() => source.emit(sse("task.status", waitingStatus, DEPLOY)));
    const link = await within(stage("deployment")).findByRole("link", { name: "前往憑證設定" });
    expect(link).toHaveAttribute("href", "/projects/p-1/application?tab=secrets");

    act(() => source.emit(sse("task.status", { ...waitingStatus, status: "running", waiting_reason: null, missing_secrets: undefined }, DEPLOY)));
    await waitFor(() => expect(within(stage("deployment")).getByText("執行中")).toBeInTheDocument());
    expect(screen.queryByTestId("code-stage-secrets")).not.toBeInTheDocument();
  });

  it("父任務 waiting_user（等待憑證）不顯示「等待你的回覆」", async () => {
    const { sources } = setup();
    const source = await connected(sources);
    await screen.findByTestId("code-stages");
    act(() => source.emit(sse("task.status", waitingStatus, DEPLOY)));
    act(() =>
      source.emit(
        sse(
          "task.status",
          {
            task_id: T,
            parent_task_id: null,
            conversation_id: "c-1",
            stage: null,
            status: "waiting_user",
            error: null,
            waiting_reason: "secrets",
            missing_secrets: ["SMTP_PASSWORD"],
          },
          T,
        ),
      ),
    );
    await waitFor(() => expect(screen.getByTestId("code-notices")).toHaveTextContent("缺少應用憑證：SMTP_PASSWORD"));
    expect(screen.queryByTestId("waiting-user")).not.toBeInTheDocument();
  });
});
