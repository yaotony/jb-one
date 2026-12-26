import type { Metadata } from "next";

import { PageHeader } from "@/components/layout/page-header";
import { IncidentsList } from "@/components/ops/incidents-list";
import { OpsTabs } from "@/components/ops/ops-tabs";

export const metadata: Metadata = { title: "異常紀錄" };

export default function Page() {
  return (
    <>
      <PageHeader title="異常紀錄" description="維運中心：每個告警都是一筆可以追蹤到關閉的異常。" />
      <OpsTabs />
      <IncidentsList />
    </>
  );
}
