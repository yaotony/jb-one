import type { Metadata } from "next";

import { AgentCenterTabs } from "@/components/agents/agent-center-tabs";
import { TaskDetail } from "@/components/agents/task-detail";
import { PageHeader } from "@/components/layout/page-header";

export const metadata: Metadata = { title: "任務明細" };

export default async function TaskDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return (
    <>
      <PageHeader title="任務明細" description="AI Agent 中心：任務樹、每次執行的日誌，可從這裡取消或接管。" />
      <AgentCenterTabs />
      <TaskDetail taskId={id} />
    </>
  );
}
