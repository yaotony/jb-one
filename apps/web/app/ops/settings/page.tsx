import type { Metadata } from "next";

import { PageHeader } from "@/components/layout/page-header";
import { OpsSettings } from "@/components/ops/ops-settings";
import { OpsTabs } from "@/components/ops/ops-tabs";

export const metadata: Metadata = { title: "維運設定" };

export default function Page() {
  return (
    <>
      <PageHeader title="維運設定" description="維運中心：自動修復總開關、白名單動作的啟用與每小時上限。" />
      <OpsTabs />
      <OpsSettings />
    </>
  );
}
