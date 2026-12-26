"use client";

import Link from "next/link";

import { Button } from "@/components/ui/button";
import { useAuth } from "@/components/auth/auth-provider";

/**
 * 側欄底部使用者區：已登入顯示姓名、部門、角色、「通知偏好」與登出；其餘維持「尚未登入」。
 * 「通知偏好」在設定頁（#63），任何登入者都能改自己的；側欄的「設定」只對 settings.manage 顯示，所以入口放這裡。
 */
export function UserPanel() {
  const { status, me, signOut } = useAuth();

  return (
    <div className="border-t border-dashed border-white/25 px-4 py-3 max-tablet:hidden">
      <p className="text-[12.5px] opacity-70">使用者</p>
      {status === "authenticated" && me ? (
        <>
          <p className="font-medium" data-testid="user-name">
            {me.username}
          </p>
          <p className="text-[12.5px] opacity-85">{me.department.name}</p>
          <p className="text-[12.5px] opacity-85">{me.roles.map((role) => role.name).join("、") || "尚未指派角色"}</p>
          <div className="mt-2 flex items-center gap-1">
            <Link
              href="/settings#notification-preferences-title"
              className="-ml-1.5 rounded px-1.5 py-1 text-[13px] text-[var(--on-ink)]/85 underline-offset-2 hover:bg-white/10 hover:text-[var(--on-ink)]"
            >
              通知偏好
            </Link>
            <Button
              variant="text"
              className="text-[var(--on-ink)]/85 hover:bg-white/10 hover:text-[var(--on-ink)]"
              onClick={() => void signOut()}
            >
              登出
            </Button>
          </div>
        </>
      ) : (
        <p className="font-medium">{status === "loading" ? "載入中…" : "尚未登入"}</p>
      )}
    </div>
  );
}
