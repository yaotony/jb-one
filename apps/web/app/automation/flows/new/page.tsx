import type { Metadata } from "next";

import { AutomationCenterTabs } from "@/components/automation/automation-center-tabs";
import { FlowCreateForm } from "@/components/automation/flow-form";
import { PageHeader } from "@/components/layout/page-header";

export const metadata: Metadata = { title: "新增流程" };

export default function NewAutomationFlowPage() {
  return (
    <>
      <PageHeader title="新增流程" description="自動化中心：選專案與觸發事件，貼上 n8n workflow JSON。" />
      <AutomationCenterTabs />
      <FlowCreateForm />
    </>
  );
}
