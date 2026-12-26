import type { Metadata } from "next";

import { AutomationCenterTabs } from "@/components/automation/automation-center-tabs";
import { FlowDetail } from "@/components/automation/flow-detail";
import { PageHeader } from "@/components/layout/page-header";

export const metadata: Metadata = { title: "流程詳情" };

export default async function AutomationFlowPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return (
    <>
      <PageHeader title="流程詳情" description="自動化中心：啟用、停用、版本與執行紀錄。" />
      <AutomationCenterTabs />
      <FlowDetail flowId={id} />
    </>
  );
}
