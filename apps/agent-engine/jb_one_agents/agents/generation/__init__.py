"""四個 DSL Agent（A03 應用架構、A05 資料模型、A04 UI、A08 流程）與 `app_release` 階段共用的
元件（#86）：生成子圖、片段驗證與組裝、產出卡、唯讀的 DSL Schema 查詢工具。
不放 prompt（各 Agent 自己的）。
"""

from jb_one_agents.agents.generation.artifacts import build_artifact
from jb_one_agents.agents.generation.core import (
    GENERATION_MAX_TURNS,
    GenerationSpec,
    generation_step_labels,
    run_generation_stage,
)
from jb_one_agents.agents.generation.fragments import (
    FragmentModel,
    assemble_dsl,
    derive_skeleton,
    provisional_dsl,
    stage_issues,
)
from jb_one_agents.agents.generation.release import (
    RELEASE_STEP_LABELS,
    AppReleaseInputs,
    AppReleaseRuntime,
    DeployOutcome,
    DryRunOutcome,
    run_app_release,
)
from jb_one_agents.agents.generation.schema_tool import (
    DSL_SCHEMA_SECTIONS,
    READ_DSL_SCHEMA_TOOL,
    READ_DSL_SCHEMA_TOOL_NAME,
    read_dsl_schema,
)

__all__ = [
    "DSL_SCHEMA_SECTIONS",
    "GENERATION_MAX_TURNS",
    "READ_DSL_SCHEMA_TOOL",
    "READ_DSL_SCHEMA_TOOL_NAME",
    "RELEASE_STEP_LABELS",
    "AppReleaseInputs",
    "AppReleaseRuntime",
    "DeployOutcome",
    "DryRunOutcome",
    "FragmentModel",
    "GenerationSpec",
    "assemble_dsl",
    "build_artifact",
    "derive_skeleton",
    "generation_step_labels",
    "provisional_dsl",
    "read_dsl_schema",
    "run_app_release",
    "run_generation_stage",
    "stage_issues",
]
