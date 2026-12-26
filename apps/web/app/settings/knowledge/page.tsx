import type { Metadata } from "next";

import { AdminTabs } from "@/components/admin/admin-tabs";
import { KnowledgeAdmin } from "@/components/admin/knowledge-admin";
import { PageHeader } from "@/components/layout/page-header";

export const metadata: Metadata = { title: "知識庫" };

export default function KnowledgeAdminPage() {
  return (
    <>
      <PageHeader title="知識庫" />
      <AdminTabs />
      <KnowledgeAdmin />
    </>
  );
}
