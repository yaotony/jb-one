import type { Application } from "@jb-one/shared-types";

import { formatDateTime } from "@/components/admin/users-admin";
import { Copy } from "@/components/ui/copy";

import { DASH, DeploymentPill, TRIGGER_LABEL, versionLabel } from "./application-status";

/** 一列「名稱：值」；兩張環境卡共用同一組欄位與樣式。 */
function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <>
      <dt className="text-ink-3">{label}</dt>
      <dd>{children}</dd>
    </>
  );
}

/**
 * 測試、正式兩張環境卡並排（P5-f #78）：版本、環境狀態、最後部署時間；正式環境另有首次發布時間，
 * 以及最近一筆部署不是發布核准觸發時的來源（例如自動回復）。
 * 還沒發布時版本顯示「尚未發布」，其餘為「—」。
 */
export function EnvironmentCards({ application }: { application: Application }) {
  const production = application.environments?.production?.last_deployment ?? null;
  const testLast = application.environments?.test?.last_deployment ?? null;
  return (
    <div className="grid gap-5 md:grid-cols-2">
      <Copy paper="white" aria-labelledby="app-test-title">
        <h2 id="app-test-title" className="mb-3">
          測試環境
        </h2>
        <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-2">
          <Row label="目前測試版本">
            <span className="data">
              {application.test_version === null ? (
                <span className="font-sans text-ink-3">尚未部署</span>
              ) : (
                versionLabel(application.test_version)
              )}
            </span>
          </Row>
          <Row label="測試環境狀態">
            <DeploymentPill status={application.test_environment_status} />
          </Row>
          <Row label="最後部署時間">
            <span className="data">{testLast ? formatDateTime(testLast.completed_at) : DASH}</span>
          </Row>
        </dl>
      </Copy>

      <Copy paper="white" aria-labelledby="app-production-title">
        <h2 id="app-production-title" className="mb-3">
          正式環境
        </h2>
        <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-2">
          <Row label="正式版本">
            <span className="data">
              {application.current_version === null ? (
                <span className="font-sans text-ink-3">尚未發布</span>
              ) : (
                versionLabel(application.current_version)
              )}
            </span>
          </Row>
          <Row label="正式環境狀態">
            <DeploymentPill status={application.production_environment_status} />
          </Row>
          <Row label="最後部署時間">
            <span className="data">{formatDateTime(application.production_deployed_at)}</span>
          </Row>
          <Row label="首次發布時間">
            <span className="data">{formatDateTime(application.published_at)}</span>
          </Row>
          {production && production.triggered_by !== "release" ? (
            <Row label="最近部署來源">{TRIGGER_LABEL[production.triggered_by] ?? production.triggered_by}</Row>
          ) : null}
        </dl>
      </Copy>
    </div>
  );
}
