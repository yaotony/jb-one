import type { Metadata } from "next";

import { AutomationCenterTabs } from "@/components/automation/automation-center-tabs";
import { FlowsList } from "@/components/automation/flows-list";
import { PageHeader } from "@/components/layout/page-header";

export const metadata: Metadata = { title: "工作流程" };

export default function AutomationFlowsPage() {
  return (
    <>
      <PageHeader title="工作流程" description="自動化中心：專案事件或排程觸發、由 n8n 執行的流程。" />
      <AutomationCenterTabs />
      <FlowsList />
    </>
  );
}
