import type {
  AppRoleAssignmentsData,
  AppSecretsData,
  AppVersionDetail,
  AppVersionSummary,
  Application,
  CreateDeploymentRequest,
  DeploymentDetail,
  DeploymentEnvironment,
  DeploymentListItem,
  DeploymentSummary,
  ListApplicationsParams,
  ListDeploymentsParams,
  ReplaceAppRoleAssignmentsRequest,
  RollbackRequest,
  TestDataResetRequest,
  TestDataResetResult,
  UpdateAppSecretsRequest,
  UpdateApplicationRequest,
  VersionCompareData,
} from "@jb-one/shared-types";

import { authFetch, type ApiClientOptions, type ApiResult } from "./api-client";

/** 應用程式中心的 API 呼叫（P3-b #81）：一律走 `authFetch`，401 時 refresh 一次再重試。 */
function request<T>(path: string, init: RequestInit = {}, options?: ApiClientOptions): Promise<ApiResult<T>> {
  const headers = init.body !== undefined ? { "Content-Type": "application/json" } : undefined;
  return authFetch<T>(path, { ...init, headers }, options);
}

const enc = encodeURIComponent;

export function listApplications(params: ListApplicationsParams = {}, options?: ApiClientOptions) {
  const query = new URLSearchParams();
  query.set("page", String(params.page ?? 1));
  query.set("page_size", String(params.pageSize ?? 20));
  if (params.q?.trim()) query.set("q", params.q.trim());
  if (params.departmentId) query.set("department_id", params.departmentId);
  if (params.status) query.set("status", params.status);
  if (params.published !== undefined) query.set("published", String(params.published));
  if (params.mine === true) query.set("mine", "true");
  return request<Application[]>(`/api/v1/applications?${query.toString()}`, {}, options);
}

export function getApplication(id: string, options?: ApiClientOptions) {
  return request<Application>(`/api/v1/applications/${enc(id)}`, {}, options);
}

export function getProjectApplication(projectId: string, options?: ApiClientOptions) {
  return request<Application>(`/api/v1/projects/${enc(projectId)}/application`, {}, options);
}

export function updateApplication(id: string, body: UpdateApplicationRequest, options?: ApiClientOptions) {
  return request<Application>(
    `/api/v1/applications/${enc(id)}`,
    { method: "PATCH", body: JSON.stringify(body) },
    options,
  );
}

function pageQuery(page?: number): string {
  return page === undefined ? "" : `?page=${page}`;
}

export function listAppVersions(id: string, page?: number, options?: ApiClientOptions) {
  return request<AppVersionSummary[]>(`/api/v1/applications/${enc(id)}/versions${pageQuery(page)}`, {}, options);
}

export function getAppVersion(versionId: string, options?: ApiClientOptions) {
  return request<AppVersionDetail>(`/api/v1/app-versions/${enc(versionId)}`, {}, options);
}

export function listDeployments(id: string, page?: number, options?: ApiClientOptions) {
  return request<DeploymentSummary[]>(`/api/v1/applications/${enc(id)}/deployments${pageQuery(page)}`, {}, options);
}

/** 正式環境的部署紀錄（後端 `environment=production` 篩選，P5-e2 #77）；一次取最多 100 筆。 */
export function listProductionDeployments(id: string, options?: ApiClientOptions) {
  return request<DeploymentSummary[]>(
    `/api/v1/applications/${enc(id)}/deployments?environment=production&page_size=100`,
    {},
    options,
  );
}

/** 部署管理中心：跨應用的部署列表（P5-f #78）；不含 plan／log，要看全文用 `getDeployment`。 */
export function listAllDeployments(params: ListDeploymentsParams = {}, options?: ApiClientOptions) {
  const query = new URLSearchParams();
  query.set("page", String(params.page ?? 1));
  query.set("page_size", String(params.pageSize ?? 20));
  if (params.applicationId) query.set("application_id", params.applicationId);
  if (params.environment) query.set("environment", params.environment);
  if (params.status) query.set("status", params.status);
  if (params.triggeredBy) query.set("triggered_by", params.triggeredBy);
  if (params.from) query.set("from", params.from);
  if (params.to) query.set("to", params.to);
  return request<DeploymentListItem[]>(`/api/v1/deployments?${query.toString()}`, {}, options);
}

export function getRoleAssignments(id: string, options?: ApiClientOptions) {
  return request<AppRoleAssignmentsData>(`/api/v1/applications/${enc(id)}/role-assignments`, {}, options);
}

export function replaceRoleAssignments(
  id: string,
  body: ReplaceAppRoleAssignmentsRequest,
  options?: ApiClientOptions,
) {
  return request<AppRoleAssignmentsData>(
    `/api/v1/applications/${enc(id)}/role-assignments`,
    { method: "PUT", body: JSON.stringify(body) },
    options,
  );
}

/** 建立測試環境部署（202）：回的是 queued 的部署摘要，之後用 `getDeployment` 輪詢結果。 */
export function createDeployment(id: string, body: CreateDeploymentRequest, options?: ApiClientOptions) {
  return request<DeploymentSummary>(
    `/api/v1/applications/${enc(id)}/deployments`,
    { method: "POST", body: JSON.stringify(body) },
    options,
  );
}

export function getDeployment(deploymentId: string, options?: ApiClientOptions) {
  return request<DeploymentDetail>(`/api/v1/deployments/${enc(deploymentId)}`, {}, options);
}

/** 清空測試環境資料（保留結構）；`confirm_code` 要等於應用代碼。 */
export function resetTestData(id: string, body: TestDataResetRequest, options?: ApiClientOptions) {
  return request<TestDataResetResult>(
    `/api/v1/applications/${enc(id)}/test-data/reset`,
    { method: "POST", body: JSON.stringify(body) },
    options,
  );
}

/** 把測試環境切回指定版本（202）：回的是 queued 的部署摘要，之後用 `getDeployment` 輪詢結果。 */
export function rollbackTestEnvironment(id: string, body: RollbackRequest, options?: ApiClientOptions) {
  return request<DeploymentSummary>(
    `/api/v1/applications/${enc(id)}/environments/test/rollback`,
    { method: "POST", body: JSON.stringify(body) },
    options,
  );
}

/** 兩個版本的比較：每個服務的 image digest／檔案差異，以及 DSL 差異。 */
export function compareVersions(id: string, from: string, to: string, options?: ApiClientOptions) {
  const query = new URLSearchParams({ from, to });
  return request<VersionCompareData>(
    `/api/v1/applications/${enc(id)}/versions/compare?${query.toString()}`,
    {},
    options,
  );
}

/** 應用憑證的名稱與是否已設定（不回值）；測試與正式環境的憑證各自獨立。 */
export function getAppSecrets(id: string, environment: DeploymentEnvironment, options?: ApiClientOptions) {
  return request<AppSecretsData>(`/api/v1/applications/${enc(id)}/secrets?environment=${environment}`, {}, options);
}

/** 設定或刪除（值為 null）應用憑證；只有列出的名稱會變動，回與 GET 相同的資料。 */
export function updateAppSecrets(
  id: string,
  environment: DeploymentEnvironment,
  body: UpdateAppSecretsRequest,
  options?: ApiClientOptions,
) {
  return request<AppSecretsData>(
    `/api/v1/applications/${enc(id)}/secrets?environment=${environment}`,
    { method: "PUT", body: JSON.stringify(body) },
    options,
  );
}
