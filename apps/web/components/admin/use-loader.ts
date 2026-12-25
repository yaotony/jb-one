"use client";

import * as React from "react";

import type { ApiResult } from "@/lib/api-client";

export type LoadState<T> =
  | { status: "loading" }
  | { status: "ready"; data: T }
  | { status: "error"; result: Extract<ApiResult<T>, { ok: false }> };

/** 載入資料；`reload()` 重新載入（儲存後刷新列表用）。 */
export function useLoader<T>(load: () => Promise<ApiResult<T>>, deps: React.DependencyList) {
  const [state, setState] = React.useState<LoadState<T>>({ status: "loading" });
  const [tick, setTick] = React.useState(0);

  React.useEffect(() => {
    let cancelled = false;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- 重新載入時先回到載入中
    setState((previous) => (previous.status === "ready" ? previous : { status: "loading" }));
    load().then((result) => {
      if (cancelled) return;
      setState(result.ok ? { status: "ready", data: result.data } : { status: "error", result });
    });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 由呼叫端用 deps 控制何時重新載入
  }, [...deps, tick]);

  const reload = React.useCallback(() => setTick((value) => value + 1), []);
  return { state, reload };
}
