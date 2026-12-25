import type { Metadata } from "next";

import { AutomationCenterTabs } from "@/components/automation/automation-center-tabs";
import { SchedulesList } from "@/components/automation/schedules-list";
import { PageHeader } from "@/components/layout/page-header";

export const metadata: Metadata = { title: "排程管理" };

export default function AutomationSchedulesPage() {
  return (
    <>
      <PageHeader title="排程管理" description="自動化中心：以 cron 定時觸發的流程與下次執行時間。" />
      <AutomationCenterTabs />
      <SchedulesList />
    </>
  );
}
