import type { Metadata } from "next";

import { AdminTabs } from "@/components/admin/admin-tabs";
import { SecurityAdmin } from "@/components/admin/security-admin";
import { PageHeader } from "@/components/layout/page-header";

export const metadata: Metadata = { title: "資安掃描" };

export default function SecurityAdminPage() {
  return (
    <>
      <PageHeader title="資安掃描" />
      <AdminTabs />
      <SecurityAdmin />
    </>
  );
}
