import type { Metadata } from "next";

import { ApplicationCenterTabs } from "@/components/applications/application-center-tabs";
import { MyInbox } from "@/components/applications/my-inbox";
import { PageHeader } from "@/components/layout/page-header";

export const metadata: Metadata = { title: "我的待簽" };

export default function MyInboxPage() {
  return (
    <>
      <PageHeader title="我的待簽" description="所有應用中等你簽核的項目。" />
      <ApplicationCenterTabs />
      <MyInbox />
    </>
  );
}
