import type { Metadata } from "next";

import { ApplicationCenterTabs } from "@/components/applications/application-center-tabs";
import { ApplicationsList } from "@/components/applications/applications-list";
import { PageHeader } from "@/components/layout/page-header";

export const metadata: Metadata = { title: "全部應用" };

export default function ApplicationsPage() {
  return (
    <>
      <PageHeader title="全部應用" description="應用程式中心：你看得到的所有應用。" />
      <ApplicationCenterTabs />
      <ApplicationsList mine={false} />
    </>
  );
}
