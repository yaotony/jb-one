import type { Metadata } from "next";

import { AdminTabs } from "@/components/admin/admin-tabs";
import { RolesAdmin } from "@/components/admin/roles-admin";
import { PageHeader } from "@/components/layout/page-header";

export const metadata: Metadata = { title: "角色權限" };

export default function RolesAdminPage() {
  return (
    <>
      <PageHeader title="角色權限" />
      <AdminTabs />
      <RolesAdmin />
    </>
  );
}
