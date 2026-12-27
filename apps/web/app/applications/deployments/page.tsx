import type { Metadata } from "next";

import { ApplicationCenterTabs } from "@/components/applications/application-center-tabs";
import { DeploymentsCenter } from "@/components/applications/deployments-center";
import { PageHeader } from "@/components/layout/page-header";

export const metadata: Metadata = { title: "部署管理" };

export default function DeploymentsPage() {
  return (
    <>
      <PageHeader title="部署管理" description="跨應用的部署紀錄：你看得到的應用的測試與正式環境部署。" />
      <ApplicationCenterTabs />
      <DeploymentsCenter />
    </>
  );
}
