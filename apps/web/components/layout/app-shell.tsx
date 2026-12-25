import * as React from "react";

import { Sidebar } from "./sidebar";
import { Topbar } from "./topbar";

/** 共用殼：左側欄 232px ＋ 主區（頂欄＋內容）；窄於 820px 側欄在上方。 */
export function AppShell({ children }: { children: React.ReactNode }) {
  return (
    <div data-testid="app-shell" className="flex min-h-screen max-tablet:flex-col">
      <Sidebar />
      <div className="flex min-w-0 flex-1 flex-col">
        <Topbar />
        <main className="flex-1 px-6 py-5 max-tablet:px-3">{children}</main>
      </div>
    </div>
  );
}
