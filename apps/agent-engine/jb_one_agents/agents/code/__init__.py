"""程式碼階段（#53）共用的介面與流程：A05 Database、A06 Backend、A07 Frontend 與建置與檢查階段。

- `ports`：`CodeRuntime`（worker 實作）與輸入輸出型別
- `workspace`：feature branch 的模板骨架、manifest、PR 標題與描述
- `loop`：寫程式的工具迴圈（`submit_work` 結束）
- `pipeline`：一個服務從實作到建置通過（含自動修正迴圈的終止條件）
- `graph`：A06／A07 共用的 LangGraph 子圖骨架
- `build_stage`：建置與檢查階段（平台邏輯，不呼叫模型）
- `deploy_stage`：測試環境部署階段（合併、正式 image、版本、部署；平台邏輯，P4-f #54）
"""

from jb_one_agents.agents.code.build_stage import AWAITING_MERGE, run_build_stage, verify_services
from jb_one_agents.agents.code.deploy_stage import (
    DEPLOYED,
    DeploymentResult,
    ReleaseImage,
    ReleaseRuntime,
    ReleaseVersion,
    run_deployment_stage,
)
from jb_one_agents.agents.code.ports import (
    PLATFORM_BUILD_ERRORS,
    BuildOutcome,
    CheckSummary,
    CodeContext,
    CodeRuntime,
    Revision,
    ServiceState,
)

__all__ = [
    "AWAITING_MERGE",
    "DEPLOYED",
    "PLATFORM_BUILD_ERRORS",
    "BuildOutcome",
    "CheckSummary",
    "CodeContext",
    "CodeRuntime",
    "DeploymentResult",
    "ReleaseImage",
    "ReleaseRuntime",
    "ReleaseVersion",
    "Revision",
    "ServiceState",
    "run_build_stage",
    "run_deployment_stage",
    "verify_services",
]
