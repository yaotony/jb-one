import type { Metadata } from "next";

import { AgentCenterTabs } from "@/components/agents/agent-center-tabs";
import { TasksAdmin } from "@/components/agents/tasks-admin";
import { PageHeader } from "@/components/layout/page-header";

export const metadata: Metadata = { title: "任務管理" };

export default function TasksPage() {
  return (
    <>
      <PageHeader title="任務管理" description="AI Agent 中心：全部 AI 任務的專案、發起人、Agent、狀態、Token 與成本。" />
      <AgentCenterTabs />
      <TasksAdmin />
    </>
  );
}
