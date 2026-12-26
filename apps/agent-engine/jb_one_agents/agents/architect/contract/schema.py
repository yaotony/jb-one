"""服務合約的輸出 schema（#52）：Architect Agent 用強制工具 `submit_service_contract` 提交。

一個服務的欄位就是 `jb_one_codegen.ServiceContract` 的超集合：

- `name`、`kind`：`render_service(kind, name, …)` 的參數（應用 repo 的子目錄名稱與種類）。
- `title`、`purpose`、`required_secrets`、`endpoints`、`routes`、`api_service`：原樣進 codegen
  合約（`ContractService.codegen_contract()`）。
- 只在平台用、不進 codegen 合約：`change`（`new` 新增服務／`existing` 修改既有服務）、
  `rationale`（為什麼 Application DSL 做不到）、`requirement_refs`（對應的需求編號）、
  `tables`（服務自己需要的資料表，P4-e 的 Database Agent 依此產生 migration）。

每個服務在 model validator 裡直接呼叫 `jb_one_codegen.parse_contract()`，所以通過這份 schema 的合約
一定能交給模板渲染（端點路徑、保留名稱、重複等規則與 codegen 完全一致）。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from jb_one_codegen import CodegenError
from jb_one_codegen.contract import (
    SECRET_NAME_PATTERN,
    SERVICE_NAME_PATTERN,
    HttpMethod,
    ServiceContract,
    ServiceKind,
    parse_contract,
)
from jb_one_llm import ToolDefinition

SUBMIT_CONTRACT_TOOL_NAME = "submit_service_contract"
CONTRACT_SCHEMA_VERSION = 1
MAX_SERVICES = 10
TABLE_NAME_PATTERN = r"^[a-z][a-z0-9_]{1,62}$"

ChangeKind = Literal["new", "existing"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ContractEndpoint(_Model):
    method: HttpMethod
    path: str = Field(min_length=1, max_length=200, description="以 / 開頭，參數寫成 {name}")
    summary: str = Field(min_length=1, max_length=60, description="這個端點做什麼（一句話）")


class ContractRoute(_Model):
    path: str = Field(min_length=1, max_length=200, description="以 / 開頭、不帶參數")
    title: str = Field(min_length=1, max_length=100)


class ContractTable(_Model):
    name: str = Field(pattern=TABLE_NAME_PATTERN, description="小寫英文與底線")
    purpose: str = Field(min_length=1, max_length=500, description="存什麼、主要欄位")


class ContractService(_Model):
    name: str = Field(pattern=SERVICE_NAME_PATTERN.pattern)
    kind: ServiceKind
    change: ChangeKind
    title: str = Field(default="", max_length=100)
    purpose: str = Field(min_length=1, max_length=1000)
    rationale: str = Field(min_length=1, max_length=1000)
    requirement_refs: list[str] = Field(default_factory=list, max_length=30)
    endpoints: list[ContractEndpoint] = Field(default_factory=list, max_length=50)
    routes: list[ContractRoute] = Field(default_factory=list, max_length=30)
    api_service: str | None = None
    tables: list[ContractTable] = Field(default_factory=list, max_length=20)
    required_secrets: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def _check(self) -> ContractService:
        if self.kind == "api" and not self.endpoints:
            raise ValueError(f"api 服務 {self.name} 至少要有一個 endpoint")
        if self.kind == "page" and not self.routes:
            raise ValueError(f"page 服務 {self.name} 至少要有一個 route")
        if self.kind == "page" and self.tables:
            raise ValueError(
                f"page 服務 {self.name} 不能有自己的資料表；資料表放在它呼叫的 api 服務"
            )
        names = [t.name for t in self.tables]
        if len(set(names)) != len(names):
            raise ValueError(f"服務 {self.name} 的資料表名稱重複")
        try:
            parse_contract(self.kind, self.codegen_contract())
        except CodegenError as exc:
            raise ValueError(f"服務 {self.name}：{exc}") from None
        return self

    def codegen_contract(self) -> dict[str, Any]:
        """轉成 `jb_one_codegen.ServiceContract` 的欄位（`render_service` 直接吃）。"""
        return {
            "title": self.title,
            "purpose": self.purpose,
            "required_secrets": list(self.required_secrets),
            "endpoints": [e.model_dump() for e in self.endpoints],
            "routes": [r.model_dump() for r in self.routes],
            "api_service": self.api_service,
        }

    def to_codegen(self) -> ServiceContract:
        return parse_contract(self.kind, self.codegen_contract())


class ServiceContractOutput(_Model):
    """`submit_service_contract` 的輸入；加上 schema_version 就是 `specifications.structured`。"""

    mode: Literal["new", "revision"] = "new"
    summary: str = Field(min_length=1, max_length=3000, description="整體說明（給 Owner 看）")
    dsl_scope: list[str] = Field(
        default_factory=list, max_length=50, description="由 Application DSL 涵蓋的需求"
    )
    services: list[ContractService] = Field(default_factory=list, max_length=MAX_SERVICES)
    change_summary: str = Field(default="", max_length=3000)
    open_questions: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def _check(self) -> ServiceContractOutput:
        names = [s.name for s in self.services]
        duplicated = sorted({n for n in names if names.count(n) > 1})
        if duplicated:
            raise ValueError(f"服務名稱重複：{'、'.join(duplicated)}")
        return self

    def structured(self) -> dict[str, Any]:
        return {"schema_version": CONTRACT_SCHEMA_VERSION, **self.model_dump(mode="json")}

    def codegen_services(self) -> list[tuple[str, str, dict[str, Any]]]:
        """`jb_one_codegen.render_repo()` 的輸入：[(kind, name, contract)]。

        注意：page 服務的 `api_service` 可以指向應用裡既有、但這份合約沒列出的 api 服務
        （`contract_problems` 允許）；這時要先和既有服務合併成完整清單再交給 `render_repo`，
        否則它會因為找不到那個 api 服務而丟 `CodegenError`（P4-e #53 接手時處理）。
        """
        return [(s.kind, s.name, s.codegen_contract()) for s in self.services]


def parse_service_contract(structured: dict[str, Any]) -> ServiceContractOutput:
    """讀回 `specifications.structured`（P4-e 之後的 Agent 用）；格式不符丟 ValidationError。"""
    data = {k: v for k, v in structured.items() if k != "schema_version"}
    return ServiceContractOutput.model_validate(data)


def _inline_refs(node: Any, defs: dict[str, Any]) -> Any:
    """把 Pydantic 產生的 `$ref` 展開成內嵌 schema（工具 schema 不帶 `$defs`），順便拿掉 title。"""
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str):
            return _inline_refs(defs[ref.rsplit("/", 1)[-1]], defs)
        return {
            k: _inline_refs(v, defs)
            for k, v in node.items()
            # 只拿掉 schema 註記的 title（字串），不能拿掉名為 title 的屬性
            if k != "$defs" and not (k == "title" and isinstance(v, str))
        }
    if isinstance(node, list):
        return [_inline_refs(item, defs) for item in node]
    return node


def contract_tool_schema() -> dict[str, Any]:
    schema = ServiceContractOutput.model_json_schema()
    inlined: dict[str, Any] = _inline_refs(schema, schema.get("$defs", {}))
    return inlined


SUBMIT_CONTRACT_TOOL = ToolDefinition(
    name=SUBMIT_CONTRACT_TOOL_NAME,
    description=(
        "提交服務合約：哪些需求由 Application DSL 涵蓋、哪些要拆成程式碼服務（api／page）。"
        "全部由 DSL 涵蓋時 services 給空陣列。"
    ),
    input_schema=contract_tool_schema(),
)

__all__ = [
    "CONTRACT_SCHEMA_VERSION",
    "MAX_SERVICES",
    "SECRET_NAME_PATTERN",
    "SUBMIT_CONTRACT_TOOL",
    "SUBMIT_CONTRACT_TOOL_NAME",
    "ContractEndpoint",
    "ContractRoute",
    "ContractService",
    "ContractTable",
    "ServiceContractOutput",
    "ValidationError",
    "contract_tool_schema",
    "parse_service_contract",
]
