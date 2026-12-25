import type { Metadata } from "next";

import { AdminTabs } from "@/components/admin/admin-tabs";
import { DepartmentsAdmin } from "@/components/admin/departments-admin";
import { PageHeader } from "@/components/layout/page-header";

export const metadata: Metadata = { title: "部門管理" };

export default function DepartmentsAdminPage() {
  return (
    <>
      <PageHeader title="部門管理" />
      <AdminTabs />
      <DepartmentsAdmin />
    </>
  );
}
