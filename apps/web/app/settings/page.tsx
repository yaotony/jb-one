import type { Metadata } from "next";

import { DesignShowcase } from "@/components/design/design-showcase";
import { PageHeader } from "@/components/layout/page-header";
import { NotificationPreferences } from "@/components/settings/notification-preferences";

export const metadata: Metadata = { title: "設定" };

export default function SettingsPage() {
  return (
    <>
      <PageHeader title="設定" />
      <NotificationPreferences />
      <DesignShowcase />
    </>
  );
}
