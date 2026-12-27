"use client";

import type { RuntimeEnv } from "@jb-one/shared-types";
import * as React from "react";

/** 目前這個應用畫面在哪個環境（正式或測試）；由 `RuntimeShell` 提供，list／form／detail 等往下取用。 */
const RuntimeEnvironmentContext = React.createContext<RuntimeEnv>("production");

export function RuntimeEnvironmentProvider({
  environment,
  children,
}: {
  environment: RuntimeEnv;
  children: React.ReactNode;
}) {
  return <RuntimeEnvironmentContext.Provider value={environment}>{children}</RuntimeEnvironmentContext.Provider>;
}

export function useRuntimeEnvironment(): RuntimeEnv {
  return React.useContext(RuntimeEnvironmentContext);
}
