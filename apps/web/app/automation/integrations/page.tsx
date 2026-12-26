import type { Metadata } from "next";

import { AutomationCenterTabs } from "@/components/automation/automation-center-tabs";
import { IntegrationsAdmin } from "@/components/integrations/integrations-admin";
import { PageHeader } from "@/components/layout/page-header";

export const metadata: Metadata = { title: "API 整合" };

export default function IntegrationsPage() {
  return (
    <>
      <PageHeader
        title="API 整合"
        description="自動化中心：外部系統連線（HTTP、SMTP、Teams、資料庫），憑證加密存放、只顯示末 4 碼。"
      />
      <AutomationCenterTabs />
      <IntegrationsAdmin />
    </>
  );
}
