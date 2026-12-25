import type { Metadata } from "next";

import { AgentCenterTabs } from "@/components/agents/agent-center-tabs";
import { AgentsAdmin } from "@/components/agents/agents-admin";
import { PageHeader } from "@/components/layout/page-header";

export const metadata: Metadata = { title: "Agent 管理" };

export default function AgentsPage() {
  return (
    <>
      <PageHeader title="Agent 管理" description="AI Agent 中心：12 個 Agent 的模型、預算、逾時與啟停。" />
      <AgentCenterTabs />
      <AgentsAdmin />
    </>
  );
}
