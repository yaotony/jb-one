import type { RuntimeManifest } from "@jb-one/shared-types";

import { authFetch, type ApiClientOptions, type ApiResult } from "./api-client";
import { API_URL, RUNTIME_URL } from "./config";

/**
 * 應用執行服務（apps/runtime，#82）的呼叫：打 `RUNTIME_URL`，帶平台的 access token。
 * runtime 回 401 時 refresh 要打平台 API（`refreshBaseUrl`），不是 runtime。
 */
export function getManifest(code: string, options?: ApiClientOptions): Promise<ApiResult<RuntimeManifest>> {
  return authFetch<RuntimeManifest>(
    `/runtime/apps/${encodeURIComponent(code)}/manifest?env=test`,
    {},
    { baseUrl: RUNTIME_URL, refreshBaseUrl: API_URL, ...options },
  );
}
