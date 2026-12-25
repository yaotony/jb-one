import type { Metadata } from "next";

import { AgentCenterTabs } from "@/components/agents/agent-center-tabs";
import { ModelsAdmin } from "@/components/agents/models-admin";
import { PageHeader } from "@/components/layout/page-header";

export const metadata: Metadata = { title: "模型管理" };

export default function ModelsPage() {
  return (
    <>
      <PageHeader title="模型管理" description="AI Agent 中心：模型供應商狀態、本月用量與成本上限。" />
      <AgentCenterTabs />
      <ModelsAdmin />
    </>
  );
}
