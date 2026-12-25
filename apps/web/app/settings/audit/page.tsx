import type { Metadata } from "next";

import { AdminTabs } from "@/components/admin/admin-tabs";
import { AuditAdmin } from "@/components/admin/audit-admin";
import { PageHeader } from "@/components/layout/page-header";

export const metadata: Metadata = { title: "操作稽核" };

export default function AuditAdminPage() {
  return (
    <>
      <PageHeader title="操作稽核" />
      <AdminTabs />
      <AuditAdmin />
    </>
  );
}
