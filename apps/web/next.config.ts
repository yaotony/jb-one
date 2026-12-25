import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // Docker image 只需要 .next/standalone，不必帶整個 node_modules
  output: "standalone",
  // shared-types 直接以 TypeScript 原始碼提供
  transpilePackages: ["@jb-one/shared-types"],
  poweredByHeader: false,
  reactStrictMode: true,
  // monorepo：standalone 的 file tracing 要從 repo 根目錄開始
  outputFileTracingRoot: new URL("../../", import.meta.url).pathname,
};

export default nextConfig;
