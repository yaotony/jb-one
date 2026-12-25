import type { Metadata } from "next";

import { AutomationCenterTabs } from "@/components/automation/automation-center-tabs";
import { FlowEditForm } from "@/components/automation/flow-form";
import { PageHeader } from "@/components/layout/page-header";

export const metadata: Metadata = { title: "編輯流程" };

export default async function EditAutomationFlowPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return (
    <>
      <PageHeader title="編輯流程" description="自動化中心：修改名稱、說明、觸發與 cron。" />
      <AutomationCenterTabs />
      <FlowEditForm flowId={id} />
    </>
  );
}
