import type { Metadata } from "next";
import { IBM_Plex_Mono, Noto_Sans_TC } from "next/font/google";

import { AuthProvider } from "@/components/auth/auth-provider";
import { ShellSwitch } from "@/components/layout/shell-switch";
import "./globals.css";

const notoSansTc = Noto_Sans_TC({
  variable: "--font-noto-sans-tc",
  weight: ["400", "500", "700"],
  display: "swap",
});

const plexMono = IBM_Plex_Mono({
  variable: "--font-plex-mono",
  weight: ["400", "500"],
  subsets: ["latin"],
  display: "swap",
});

export const metadata: Metadata = {
  title: { default: "JB One", template: "%s｜JB One" },
  description: "企業內用自然語言提出需求、由 AI Agent 團隊完成開發與部署的平台",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="zh-Hant" className={`${notoSansTc.variable} ${plexMono.variable}`}>
      <body>
        <AuthProvider>
          <ShellSwitch>{children}</ShellSwitch>
        </AuthProvider>
      </body>
    </html>
  );
}
