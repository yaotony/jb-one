import type { Metadata } from "next";

import { ApplicationCenterTabs } from "@/components/applications/application-center-tabs";
import { ApplicationsList } from "@/components/applications/applications-list";
import { PageHeader } from "@/components/layout/page-header";

export const metadata: Metadata = { title: "我的應用" };

export default function MyApplicationsPage() {
  return (
    <>
      <PageHeader title="我的應用" description="你有應用角色的應用。" />
      <ApplicationCenterTabs />
      <ApplicationsList mine />
    </>
  );
}
