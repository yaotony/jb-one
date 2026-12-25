import type { Metadata } from "next";

import { AdminTabs } from "@/components/admin/admin-tabs";
import { UsersAdmin } from "@/components/admin/users-admin";
import { PageHeader } from "@/components/layout/page-header";

export const metadata: Metadata = { title: "使用者管理" };

export default function UsersAdminPage() {
  return (
    <>
      <PageHeader title="使用者管理" />
      <AdminTabs />
      <UsersAdmin />
    </>
  );
}
