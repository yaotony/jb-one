import type { ContractService, ServiceContractDocument } from "@jb-one/shared-types";

import { Pill } from "@/components/ui/pill";

/** 後端的 structured 是任意 JSON；缺欄位時補預設值，畫面不因舊資料壞掉。 */
export function normalizeContract(raw: Record<string, unknown> | null): ServiceContractDocument | null {
  if (!raw) return null;
  const doc = raw as Partial<ServiceContractDocument>;
  return {
    schema_version: doc.schema_version ?? 1,
    mode: doc.mode === "revision" ? "revision" : "new",
    summary: doc.summary ?? "",
    dsl_scope: doc.dsl_scope ?? [],
    services: (doc.services ?? []).map((s) => ({
      ...s,
      requirement_refs: s.requirement_refs ?? [],
      endpoints: s.endpoints ?? [],
      routes: s.routes ?? [],
      api_service: s.api_service ?? null,
      tables: s.tables ?? [],
      required_secrets: s.required_secrets ?? [],
    })),
    change_summary: doc.change_summary ?? "",
    open_questions: doc.open_questions ?? [],
  };
}

/** 服務合約預覽的結構化區塊：整體說明、DSL 涵蓋範圍、服務清單。 */
export function ContractView({ contract }: { contract: ServiceContractDocument }) {
  return (
    <div className="contract" data-testid="contract-view">
      {contract.summary ? <p className="contract-summary">{contract.summary}</p> : null}
      {contract.mode === "revision" && contract.change_summary ? (
        <section className="contract-section" aria-label="本版修改">
          <h3 className="task-subhead">本版修改</h3>
          <p>{contract.change_summary}</p>
        </section>
      ) : null}
      {contract.dsl_scope.length ? (
        <section className="contract-section" aria-label="DSL 涵蓋範圍">
          <h3 className="task-subhead">Application DSL 涵蓋範圍</h3>
          <ul>
            {contract.dsl_scope.map((item, index) => (
              <li key={index}>{item}</li>
            ))}
          </ul>
        </section>
      ) : null}
      <section className="contract-section" aria-label="程式碼服務">
        <h3 className="task-subhead">程式碼服務（{contract.services.length}）</h3>
        {contract.services.length ? (
          <ul className="contract-services">
            {contract.services.map((service) => (
              <ServiceCard key={service.name} service={service} />
            ))}
          </ul>
        ) : (
          <p>全部需求由 Application DSL 涵蓋，不需要程式碼服務</p>
        )}
      </section>
      {contract.open_questions.length ? (
        <section className="contract-section" aria-label="待釐清問題">
          <h3 className="task-subhead">待釐清問題</h3>
          <ul>
            {contract.open_questions.map((question, index) => (
              <li key={index}>{question}</li>
            ))}
          </ul>
        </section>
      ) : null}
    </div>
  );
}

function ServiceCard({ service }: { service: ContractService }) {
  return (
    <li className="contract-service" data-testid={`contract-service-${service.name}`}>
      <div className="contract-service-head">
        <span className="data font-bold">{service.name}</span>
        <Pill tone="info">{service.kind}</Pill>
        <Pill tone={service.change === "new" ? "ok" : "warn"}>{service.change === "new" ? "新增" : "修改既有"}</Pill>
        {service.title ? <span className="text-ink-2">{service.title}</span> : null}
      </div>
      {service.purpose ? <p>{service.purpose}</p> : null}
      {service.rationale ? (
        <p className="text-xs text-ink-2">
          <strong>為何 DSL 做不到：</strong>
          {service.rationale}
        </p>
      ) : null}
      {service.requirement_refs.length ? (
        <p className="text-xs text-ink-2">對應需求：{service.requirement_refs.join("、")}</p>
      ) : null}
      {service.endpoints.length ? (
        <table aria-label={`${service.name} 端點`}>
          <thead>
            <tr>
              <th>Method</th>
              <th>Path</th>
              <th>說明</th>
            </tr>
          </thead>
          <tbody>
            {service.endpoints.map((endpoint, index) => (
              <tr key={index}>
                <td className="data">{endpoint.method}</td>
                <td className="data">{endpoint.path}</td>
                <td>{endpoint.summary}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
      {service.routes.length ? (
        <div>
          <h4 className="contract-label">頁面路由</h4>
          <ul aria-label={`${service.name} 路由`}>
            {service.routes.map((route, index) => (
              <li key={index}>
                <span className="data">{route.path}</span>　{route.title}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {service.api_service ? (
        <p className="text-xs">
          呼叫的 API 服務：<span className="data">{service.api_service}</span>
        </p>
      ) : null}
      {service.tables.length ? (
        <div>
          <h4 className="contract-label">資料表</h4>
          <ul aria-label={`${service.name} 資料表`}>
            {service.tables.map((table, index) => (
              <li key={index}>
                <span className="data">{table.name}</span>　{table.purpose}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {service.required_secrets.length ? (
        <p className="text-xs">
          需要的憑證：
          {service.required_secrets.map((secret) => (
            <span key={secret} className="data contract-secret">
              {secret}
            </span>
          ))}
        </p>
      ) : null}
    </li>
  );
}
