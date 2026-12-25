import type { Metadata } from "next";

import { PageHeader } from "@/components/layout/page-header";
import { MonitoringPage } from "@/components/ops/monitoring-page";
import { OpsTabs } from "@/components/ops/ops-tabs";

export const metadata: Metadata = { title: "系統監控" };

export default function Page() {
  return (
    <>
      <PageHeader title="系統監控" description="維運中心：服務健康與關鍵指標，每個指標可連到 Grafana 儀表板。" />
      <OpsTabs />
      <MonitoringPage />
    </>
  );
}
