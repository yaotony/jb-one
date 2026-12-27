"""權限碼與內建角色的唯一定義處。

- 權限碼格式 `<資源>.<動作>`；`*.read` 是唯讀，其餘都視為寫入。
- `database/seeds/seed.py` 把這裡的內容寫進 `permissions`、`roles`、`role_permissions`。
- 端點用 `require_permissions("users.read")` 宣告需要的權限碼，宣告不存在的碼會在
  啟動時直接報錯，避免打錯字變成「誰都進不去」或「誰都進得去」。
- 這裡管的是平台層級的權限。部門範圍（Department Admin 只管本部門）與 Project 可見性
  （ADR-0010）由各資源的查詢過濾另外處理，不在權限碼裡表達。
"""

from __future__ import annotations

from dataclasses import dataclass

PERMISSIONS: dict[str, str] = {
    "users.read": "檢視使用者",
    "users.manage": "建立、修改、停用使用者",
    "departments.read": "檢視部門",
    "departments.manage": "建立、修改部門",
    "roles.read": "檢視角色與權限",
    "roles.manage": "管理角色與權限指派",
    "projects.read": "檢視專案",
    "projects.create": "建立專案",
    "projects.manage": "修改、封存專案",
    "conversations.read": "檢視專案對話、訊息與附件",
    "conversations.write": "在專案對話中發言、上傳附件",
    "audit_logs.read": "檢視稽核紀錄",
    "settings.manage": "管理平台設定",
    "system.health.read": "檢視系統健康狀態",
    # ---- 外部連線（Phase 6，#61）----
    # IT Admin（全部扣 users.manage／roles.manage）自動擁有；Auditor（只 *.read）沒有。
    "integrations.manage": "管理外部連線（含測試連線）；憑證只能寫入不能讀出",
    # ---- AI Agent 中心（Phase 2）----
    "agents.read": "檢視 Agent 與模型設定",
    "agents.manage": "調整 Agent 執行設定、測試模型連線",
    "ai.usage.read": "檢視 AI 用量與成本",
    "ai.tasks.manage": "取消、重新執行任何人的 AI 任務，人工接管任務",
    # ---- Application 與程式碼服務（Phase 3 #44、Phase 4 #40／#47）----
    # Project 成員看自己專案的 Application 不需要這個碼（走 ADR-0010 的 Project 可見性）；
    # 有這個碼的人看得到全部 Application。#40 的 code_services.read 併入這個碼。
    "applications.read": "檢視全部 Application、版本、部署與程式碼服務",
    # Project Owner 對自己的 Project 自動擁有，不需要這個碼（見 services/applications.py）
    "applications.manage": "管理任何 Application（重建應用 repo、部署、切版本、應用角色指派）",
    "contracts.confirm": "確認程式碼服務合約",
    "gitea.admin": "檢視 Gitea 設定與備份狀態",
    # P4-f #54：程式碼服務的應用憑證（例如外部 API key）由 IT Admin 填寫，加密存放、不回明文
    "app_secrets.manage": "設定應用憑證（程式碼服務需要的外部 API key 等）",
    # ---- 資安掃描閘門（Phase 5 P5-c #74）----
    # 讀取（findings、門檻、最近掃描）不需要權限碼，沿用應用可見性；
    # IT Admin 依「全部扣掉」規則自動擁有
    "security.manage": "調整資安掃描門檻、新增與撤銷掃描例外",
    # ---- 發布申請（Phase 5 P5-e2 #77；ADR-0008）----
    # 有程式碼服務或破壞性變更的版本，Project owner 核准後還要這個碼的人核准；
    # 申請、owner 階段、取消沿用 Project 成員資格與 applications.read／applications.manage
    "releases.approve.admin": "核准發布申請的 IT Admin 階段（程式碼服務或破壞性變更）",
    # ---- 維運中心（Phase 7）----
    "ops.backups.read": "檢視資料庫備份紀錄",
    "ops.backups.manage": "手動觸發資料庫備份",
    "ops.incidents.read": "檢視異常紀錄與告警規則",
    "ops.incidents.manage": "確認、指派、解決、標記誤報異常紀錄，要求重新診斷、執行白名單修復動作",
    "ops.rules.manage": "調整告警規則閾值、啟用停用、管理靜音時段",
    "ops.overview.read": "檢視系統監控彙總",
    "ops.settings.manage": "調整維運設定：自動修復總開關、白名單動作的啟用與每小時上限",
    "ops.reports.read": "檢視與下載維運報告",
    "ops.reports.manage": "手動產生指定期間的維運報告",
    # ---- 自動化（Phase 6，#69）----
    "automation.read": "檢視自動化流程與事件投遞狀態（範圍依應用與 Project 可見性過濾）",
    "automation.manage": "管理自動化流程、經平台反向代理開啟 n8n 編輯器",
    # ---- 知識庫（Phase 6，#70）----
    "knowledge.read": "檢索知識庫（只回傳本部門含下層與全公司的文件）",
    "knowledge.manage": "上傳、更新、停用、刪除知識文件（Department Admin 限本部門含下層）",
}

READ_PERMISSIONS: frozenset[str] = frozenset(code for code in PERMISSIONS if code.endswith(".read"))


@dataclass(frozen=True)
class RoleDefinition:
    code: str
    name: str
    permissions: frozenset[str]


SYSTEM_ADMIN = "system_admin"
IT_ADMIN = "it_admin"
DEPARTMENT_ADMIN = "department_admin"
PROJECT_OWNER = "project_owner"
DEVELOPER = "developer"
GENERAL_USER = "general_user"
AUDITOR = "auditor"

# 規格書 2.1 的七個內建角色。對應理由：
# - System Admin：平台最高管理者，全部權限。
# - IT Admin：技術、部署、模型與整合管理（含 agents.*、ai.usage.read、ai.tasks.manage、
#   ops.backups.*、ops.incidents.*、ops.rules.manage、ops.overview.read、ops.settings.manage、
#   ops.reports.*）。
#   不含使用者管理（users.manage）與角色指派
#   （roles.manage，能指派角色就能把自己升成 System Admin，等同使用者管理）。
# - Department Admin：部門使用者及應用管理（範圍限本部門含下層，由 services/scope.py 過濾）；
#   可查稽核紀錄（audit_logs.read），但只看操作者屬於本部門樹的紀錄（services/audit_query.py）；
#   departments.manage 只能維護自己部門樹內的部門，不能建立頂層部門。
# - Project Owner：專案與需求管理；需要查使用者才能加專案成員。
# - Developer：開發專案與程式檢視，可建立專案，不能改別人的專案設定。
# - General User：提出需求，只有專案的最小權限（看得到自己參與的專案、建立專案）。
# - Auditor：只有各資源的 read（含 agents.read、ai.usage.read、applications.read、
#   ops.backups.read、ops.incidents.read、ops.overview.read、ops.reports.read，沒有
#   agents.manage、ops.backups.manage、ops.incidents.manage、ops.rules.manage、
#   ops.settings.manage、ops.reports.manage）。
# - applications.read／applications.manage／gitea.admin／app_secrets.manage：System Admin、IT Admin
#   （依上面的「全部扣掉」規則）；
#   Auditor 有 applications.read。Project Owner 對自己 Project 的 Application 自動有管理權，
#   不靠權限碼（ADR-0010 的 owner 成員）。
# - security.manage（P5-c #74）：System Admin、IT Admin（依上面的「全部扣掉」規則）；其他角色沒有。
# - releases.approve.admin（P5-e2 #77）：System Admin、IT Admin（同上）；其他角色沒有。
#   Project owner 階段不靠權限碼（看 Project 成員角色），Auditor 經 applications.read 唯讀。
#   findings 與最近掃描依應用可見性，門檻設定登入即可讀，都不需要權限碼。
# - contracts.confirm：Project Owner 角色（另外 System Admin、IT Admin 依上面規則也有）。
# - conversations.read／write：除 Auditor（只有 read）外每個角色都有；實際能看、能寫哪些
#   Project 的對話由 Project 可見性過濾器決定（ADR-0010，services/conversation_access.py）。
_CONVERSATIONS = ("conversations.read", "conversations.write")
# - automation.read（#69）：七個內建角色都有（Auditor 經 READ_PERMISSIONS）；
#   實際看得到哪些應用的自動化流程由應用／Project 可見性決定（P6-b 起）。
#   automation.manage 只有 System Admin、IT Admin（n8n 編輯器與流程啟停；一般使用者不接觸 n8n）。
_AUTOMATION_READ = "automation.read"
# - knowledge.read（#70）：七個內建角色都有（Agent 代使用者檢索時走同一套部門範圍）；
#   檢索結果只含使用者部門含下層與全公司的文件（System Admin、IT Admin 看全部），
#   見 services/knowledge_search.py。
#   knowledge.manage：System Admin、IT Admin 管全部；Department Admin 只能管本部門含下層的文件，
#   不能指定全公司（services/knowledge.py 的範圍判斷）。
_KNOWLEDGE_READ = "knowledge.read"

ROLES: tuple[RoleDefinition, ...] = (
    RoleDefinition(SYSTEM_ADMIN, "System Admin", frozenset(PERMISSIONS)),
    RoleDefinition(
        IT_ADMIN,
        "IT Admin",
        frozenset(PERMISSIONS) - {"users.manage", "roles.manage"},
    ),
    RoleDefinition(
        DEPARTMENT_ADMIN,
        "Department Admin",
        frozenset(
            {
                "users.read",
                "users.manage",
                "departments.read",
                "departments.manage",
                "roles.read",
                "projects.read",
                "projects.create",
                "projects.manage",
                "audit_logs.read",
                _AUTOMATION_READ,
                *_CONVERSATIONS,
                _KNOWLEDGE_READ,
                "knowledge.manage",
            }
        ),
    ),
    RoleDefinition(
        PROJECT_OWNER,
        "Project Owner",
        frozenset(
            {
                "users.read",
                "departments.read",
                "projects.read",
                "projects.create",
                "projects.manage",
                "contracts.confirm",
                _AUTOMATION_READ,
                *_CONVERSATIONS,
                _KNOWLEDGE_READ,
            }
        ),
    ),
    RoleDefinition(
        DEVELOPER,
        "Developer",
        frozenset(
            {
                "users.read",
                "departments.read",
                "projects.read",
                "projects.create",
                _AUTOMATION_READ,
                *_CONVERSATIONS,
                _KNOWLEDGE_READ,
            }
        ),
    ),
    RoleDefinition(
        GENERAL_USER,
        "General User",
        frozenset(
            {
                "projects.read",
                "projects.create",
                _AUTOMATION_READ,
                *_CONVERSATIONS,
                _KNOWLEDGE_READ,
            }
        ),
    ),
    RoleDefinition(AUDITOR, "Auditor", READ_PERMISSIONS),
)

ROLES_BY_CODE: dict[str, RoleDefinition] = {role.code: role for role in ROLES}


def _validate() -> None:
    for role in ROLES:
        unknown = role.permissions - PERMISSIONS.keys()
        if unknown:
            raise RuntimeError(f"角色 {role.code} 引用了不存在的權限碼：{sorted(unknown)}")


_validate()
