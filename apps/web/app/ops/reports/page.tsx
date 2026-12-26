import type { Metadata } from "next";

import { PageHeader } from "@/components/layout/page-header";
import { OpsTabs } from "@/components/ops/ops-tabs";
import { ReportsPage } from "@/components/ops/reports-page";

export const metadata: Metadata = { title: "維運報告" };

export default function Page() {
  return (
    <>
      <PageHeader title="維運報告" description="維運中心：每週一與每月 1 日自動產生，可線上閱讀或下載 PDF。" />
      <OpsTabs />
      <ReportsPage />
    </>
  );
}
