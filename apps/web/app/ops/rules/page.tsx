import type { Metadata } from "next";

import { PageHeader } from "@/components/layout/page-header";
import { OpsTabs } from "@/components/ops/ops-tabs";
import { RulesAdmin } from "@/components/ops/rules-admin";

export const metadata: Metadata = { title: "告警規則" };

export default function Page() {
  return (
    <>
      <PageHeader title="告警規則" description="維運中心：調整閾值與嚴重度、啟用或停用規則、設定靜音時段。" />
      <OpsTabs />
      <RulesAdmin />
    </>
  );
}
