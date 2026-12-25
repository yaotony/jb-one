"""平台基礎資料 seed（冪等，可重複執行）。

建立內容：
- 1 個 organization（ADR-0009：平台只服務一家公司）
- 1 個預設部門
- 7 個內建角色與權限碼，以及角色的權限對應（定義在 app/core/permissions.py）
- 12 個 Agent（定義在 integrations/llm 的 jb_one_llm/agents_catalog.py；ADR-0005）
- 12 條預設告警規則（定義在 app/services/alert_rule_catalog.py；#48）
- 初始 System Admin（只有設定 SEED_ADMIN_EMAIL 與 SEED_ADMIN_PASSWORD 時才建立）
- 示範自動化流程「文件確認通知 Project Owner」（只有設定 SEED_DEMO_FLOW_PROJECT_ID 時才建立，#63）

示範自動化流程（#63）：
- 定義來自 `integrations/n8n/workflows/jb-one-spec-confirmed-notify.json`（平台事件觸發 →
  收件人解析（Project Owner）→ 送 Email → 回報執行結果），經 `validate_definition` 驗證後寫成
  `automation_flows`（source=manual、status=draft）＋第 1 版；
  **IT Admin 在自動化中心啟用才會推送到 n8n**。
- `SEED_DEMO_FLOW_PROJECT_ID`：要放進哪個 Project（必須已存在）；
  `SEED_DEMO_FLOW_SMTP_CONNECTION_ID`（選填）：取代定義裡的 `__JB_ONE_SMTP_CONNECTION_ID__`。
- 同一個 Project 已有同名流程時不動（冪等，不覆寫 IT Admin 的修改）。

初始 System Admin：
- 必填 SEED_ADMIN_EMAIL、SEED_ADMIN_PASSWORD（至少 12 字元）；
  選填 SEED_ADMIN_EMPLOYEE_NO（預設 admin）、SEED_ADMIN_USERNAME（預設 admin）。
- 缺少必填變數時不建帳號，只印出說明。
- 帳號已存在（email、員工編號或 username 任一相同）時不會覆寫密碼，只補上 System Admin 角色。

角色權限只新增、不刪除：之後若有人在介面上調整，重跑 seed 不會把調整蓋掉。

Agent：已存在時只更新程式碼決定的 name、agent_type、implemented；IT Admin 可調的模型、
Token 預算、逾時、重試與啟用狀態不覆寫（未實作的 Agent 例外：一律維持 disabled；
剛從未實作變成已實作的 Agent 改成它的預設狀態：A03、A05～A07 enabled（#52、#53），A12 維持
disabled（#57），並把模型、預算、逾時、重試換成程式碼的預設值（#53））。

告警規則：已存在時只更新說明；IT Admin 可調的閾值、嚴重度、開關與靜音時段不覆寫。

執行：DATABASE_URL=postgresql+asyncpg://... python database/seeds/seed.py
（需要 apps/api 的 Python 環境；見 Makefile 的 seed／seed-local）
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import case, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from app.core.config import ConfigurationError, load_database_settings
from app.core.permissions import PERMISSIONS, ROLES, SYSTEM_ADMIN
from app.core.security import hash_password
from app.models import (
    Agent,
    AlertRule,
    AutomationFlow,
    AutomationFlowVersion,
    Department,
    Organization,
    Permission,
    Project,
    Role,
    RolePermission,
    User,
    UserRole,
)
from app.schemas.auth import PASSWORD_MAX_LENGTH, PASSWORD_MIN_LENGTH
from app.services.alert_rule_catalog import RULES as ALERT_RULES
from app.services.alert_rules import stored_thresholds
from app.services.automation_flows import validate_definition
from jb_one_llm.agents_catalog import AGENTS

ORGANIZATION_CODE = "jb"
ORGANIZATION_NAME = "傑報"
DEFAULT_DEPARTMENT_CODE = "default"
DEFAULT_DEPARTMENT_NAME = "預設部門"

ADMIN_EMAIL_ENV = "SEED_ADMIN_EMAIL"
ADMIN_PASSWORD_ENV = "SEED_ADMIN_PASSWORD"  # noqa: S105 - 環境變數名稱，不是密碼
ADMIN_EMPLOYEE_NO_ENV = "SEED_ADMIN_EMPLOYEE_NO"
ADMIN_USERNAME_ENV = "SEED_ADMIN_USERNAME"
DEFAULT_ADMIN_EMPLOYEE_NO = "admin"
DEFAULT_ADMIN_USERNAME = "admin"

DEMO_FLOW_PROJECT_ENV = "SEED_DEMO_FLOW_PROJECT_ID"
DEMO_FLOW_SMTP_ENV = "SEED_DEMO_FLOW_SMTP_CONNECTION_ID"
DEMO_FLOW_FILE = "jb-one-spec-confirmed-notify.json"
SMTP_CONNECTION_PLACEHOLDER = "__JB_ONE_SMTP_CONNECTION_ID__"
_WORKFLOW_DIRS = (
    Path(__file__).resolve().parents[2] / "integrations" / "n8n" / "workflows",
    Path("/srv/integrations/n8n/workflows"),
)


class SeedInputError(ValueError):
    """seed 的環境變數格式錯誤。"""


@dataclass(frozen=True)
class AdminSeed:
    email: str
    password: str
    employee_no: str
    username: str


@dataclass(frozen=True)
class DemoFlowSeed:
    project_id: uuid.UUID
    smtp_connection_id: uuid.UUID | None = None


@dataclass(frozen=True)
class SeedResult:
    admin: str  # created／exists／skipped
    demo_flow: str = "skipped"  # created／exists／skipped／project_missing


def demo_flow_from_env(env: Mapping[str, str]) -> DemoFlowSeed | None:
    """讀取示範流程設定；沒設定 Project 時回 None，格式錯誤丟 SeedInputError。"""
    raw = env.get(DEMO_FLOW_PROJECT_ENV, "").strip()
    if not raw:
        return None
    try:
        project_id = uuid.UUID(raw)
    except ValueError:
        raise SeedInputError(f"{DEMO_FLOW_PROJECT_ENV} 必須是 Project 的 UUID") from None
    smtp_raw = env.get(DEMO_FLOW_SMTP_ENV, "").strip()
    try:
        smtp_id = uuid.UUID(smtp_raw) if smtp_raw else None
    except ValueError:
        raise SeedInputError(f"{DEMO_FLOW_SMTP_ENV} 必須是外部連線的 UUID") from None
    return DemoFlowSeed(project_id=project_id, smtp_connection_id=smtp_id)


def load_demo_flow(smtp_connection_id: uuid.UUID | None = None) -> dict[str, Any]:
    """讀示範流程 JSON（repo 或 image 內的路徑），取代 SMTP 連線佔位字串。"""
    for directory in _WORKFLOW_DIRS:
        path = directory / DEMO_FLOW_FILE
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            if smtp_connection_id is not None:
                text = text.replace(SMTP_CONNECTION_PLACEHOLDER, str(smtp_connection_id))
            data: dict[str, Any] = json.loads(text)
            return data
    raise FileNotFoundError(f"找不到示範流程 {DEMO_FLOW_FILE}")


def admin_from_env(env: Mapping[str, str]) -> AdminSeed | None:
    """讀取初始 System Admin 設定；缺少必填值回傳 None，格式錯誤丟出 SeedInputError。"""
    email = env.get(ADMIN_EMAIL_ENV, "").strip()
    password = env.get(ADMIN_PASSWORD_ENV, "")
    if not email or not password:
        return None
    if "@" not in email:
        raise SeedInputError(f"{ADMIN_EMAIL_ENV} 不是有效的 email")
    if not PASSWORD_MIN_LENGTH <= len(password) <= PASSWORD_MAX_LENGTH:
        raise SeedInputError(
            f"{ADMIN_PASSWORD_ENV} 長度需介於 {PASSWORD_MIN_LENGTH}～{PASSWORD_MAX_LENGTH} 字元"
        )
    return AdminSeed(
        email=email,
        password=password,
        employee_no=env.get(ADMIN_EMPLOYEE_NO_ENV, "").strip() or DEFAULT_ADMIN_EMPLOYEE_NO,
        username=env.get(ADMIN_USERNAME_ENV, "").strip() or DEFAULT_ADMIN_USERNAME,
    )


async def _seed_organization(conn: AsyncConnection) -> uuid.UUID:
    # ADR-0009：只允許一筆 organization。已經有任何一筆就沿用，不另外建立。
    existing = await conn.scalar(select(Organization.id).order_by(Organization.created_at).limit(1))
    if existing is not None:
        return existing
    stmt = (
        insert(Organization)
        .values(code=ORGANIZATION_CODE, name=ORGANIZATION_NAME)
        .on_conflict_do_nothing(index_elements=[Organization.code])
    )
    await conn.execute(stmt)
    created = await conn.scalar(
        select(Organization.id).where(Organization.code == ORGANIZATION_CODE)
    )
    if created is None:
        raise RuntimeError("seed 失敗：無法建立 organization")
    return created


async def _seed_department(conn: AsyncConnection, organization_id: uuid.UUID) -> uuid.UUID:
    stmt = (
        insert(Department)
        .values(
            organization_id=organization_id,
            code=DEFAULT_DEPARTMENT_CODE,
            name=DEFAULT_DEPARTMENT_NAME,
        )
        .on_conflict_do_nothing(index_elements=[Department.organization_id, Department.code])
    )
    await conn.execute(stmt)
    department_id = await conn.scalar(
        select(Department.id).where(
            Department.organization_id == organization_id,
            Department.code == DEFAULT_DEPARTMENT_CODE,
        )
    )
    if department_id is None:
        raise RuntimeError("seed 失敗：無法建立預設部門")
    return department_id


async def _seed_roles(conn: AsyncConnection) -> None:
    stmt = insert(Role).values([{"code": r.code, "name": r.name} for r in ROLES])
    stmt = stmt.on_conflict_do_update(
        index_elements=[Role.code],
        set_={"name": stmt.excluded.name, "updated_at": func.now()},
        where=Role.name.is_distinct_from(stmt.excluded.name),
    )
    await conn.execute(stmt)


async def _seed_permissions(conn: AsyncConnection) -> None:
    stmt = insert(Permission).values(
        [{"code": code, "description": desc} for code, desc in PERMISSIONS.items()]
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[Permission.code],
        set_={"description": stmt.excluded.description, "updated_at": func.now()},
        where=Permission.description.is_distinct_from(stmt.excluded.description),
    )
    await conn.execute(stmt)


async def _seed_role_permissions(conn: AsyncConnection) -> None:
    role_ids = {code: rid for code, rid in await conn.execute(select(Role.code, Role.id))}
    permission_ids = {
        code: pid for code, pid in await conn.execute(select(Permission.code, Permission.id))
    }
    values = [
        {"role_id": role_ids[role.code], "permission_id": permission_ids[code]}
        for role in ROLES
        for code in sorted(role.permissions)
    ]
    stmt = (
        insert(RolePermission)
        .values(values)
        .on_conflict_do_nothing(
            index_elements=[RolePermission.role_id, RolePermission.permission_id]
        )
    )
    await conn.execute(stmt)


async def _seed_agents(conn: AsyncConnection) -> None:
    stmt = insert(Agent).values(
        [
            {
                "code": agent.code,
                "name": agent.name,
                "agent_type": agent.agent_type,
                "model_provider": agent.model_provider,
                "model_name": agent.model_name,
                "token_budget": agent.token_budget,
                "timeout_seconds": agent.timeout_seconds,
                "max_retries": agent.max_retries,
                "status": agent.default_status,
                "implemented": agent.implemented,
            }
            for agent in AGENTS
        ]
    )
    excluded = stmt.excluded
    # 剛從未實作變成已實作（#52 的 A03、#53 的 A05～A07）
    just_implemented = excluded.implemented & ~Agent.implemented

    def default_when_just_implemented(column: str) -> Any:
        # 未實作時不能調整設定，舊值不是 IT Admin 的選擇：換成程式碼的預設值；其餘保留
        return case((just_implemented, excluded[column]), else_=getattr(Agent, column))

    # 執行設定（模型、預算、逾時、重試）只在剛變成已實作時換成預設值：IT Admin 調過的值保留。
    stmt = stmt.on_conflict_do_update(
        index_elements=[Agent.code],
        set_={
            "name": excluded.name,
            "agent_type": excluded.agent_type,
            "implemented": excluded.implemented,
            "model_provider": default_when_just_implemented("model_provider"),
            "model_name": default_when_just_implemented("model_name"),
            "token_budget": default_when_just_implemented("token_budget"),
            "timeout_seconds": default_when_just_implemented("timeout_seconds"),
            "max_retries": default_when_just_implemented("max_retries"),
            # 剛變成已實作：原本是被強制 disabled，改成該 Agent 的預設狀態（A03、A05～A07 enabled；
            # 會自動動手的 A12 維持 disabled，#57）；其餘保留 IT Admin 的設定
            "status": case(
                (just_implemented, excluded.status),
                (excluded.implemented, Agent.status),
                else_="disabled",
            ),
            "updated_at": func.now(),
        },
        where=or_(
            Agent.name.is_distinct_from(excluded.name),
            Agent.agent_type.is_distinct_from(excluded.agent_type),
            Agent.implemented.is_distinct_from(excluded.implemented),
            (~excluded.implemented) & (Agent.status != "disabled"),
        ),
    )
    await conn.execute(stmt)


async def _seed_alert_rules(conn: AsyncConnection) -> None:
    stmt = insert(AlertRule).values(
        [
            {
                "code": rule.code,
                "enabled": True,
                "thresholds": stored_thresholds(rule.default_thresholds()),
                "severity": rule.severity,
                "description": rule.description,
            }
            for rule in ALERT_RULES
        ]
    )
    excluded = stmt.excluded
    # 閾值、嚴重度、開關、靜音時段不在 set_ 裡：IT Admin 調過的值保留。
    stmt = stmt.on_conflict_do_update(
        index_elements=[AlertRule.code],
        set_={"description": excluded.description, "updated_at": func.now()},
        where=AlertRule.description.is_distinct_from(excluded.description),
    )
    await conn.execute(stmt)


async def _seed_admin(conn: AsyncConnection, admin: AdminSeed, department_id: uuid.UUID) -> str:
    user_id = await conn.scalar(
        select(User.id).where(
            or_(
                func.lower(User.email) == admin.email.lower(),
                User.employee_no == admin.employee_no,
                User.username == admin.username,
            )
        )
    )
    outcome = "exists"
    if user_id is None:
        password_hash = await asyncio.to_thread(hash_password, admin.password)
        user_id = await conn.scalar(
            insert(User)
            .values(
                employee_no=admin.employee_no,
                username=admin.username,
                email=admin.email,
                password_hash=password_hash,
                department_id=department_id,
            )
            .returning(User.id)
        )
        outcome = "created"
    role_id = await conn.scalar(select(Role.id).where(Role.code == SYSTEM_ADMIN))
    await conn.execute(
        insert(UserRole)
        .values(user_id=user_id, role_id=role_id)
        .on_conflict_do_nothing(index_elements=[UserRole.user_id, UserRole.role_id])
    )
    return outcome


async def _seed_demo_flow(conn: AsyncConnection, demo: DemoFlowSeed) -> str:
    project_exists = await conn.scalar(select(Project.id).where(Project.id == demo.project_id))
    if project_exists is None:
        return "project_missing"
    raw = load_demo_flow(demo.smtp_connection_id)
    normalized = validate_definition(raw)
    meta = raw.get("meta", {}).get("jbOne", {})
    flow_id = await conn.scalar(
        insert(AutomationFlow)
        .values(
            project_id=demo.project_id,
            name=str(raw["name"]),
            description=meta.get("description"),
            trigger_event_type=str(meta["trigger_event_type"]),
            status="draft",
            source="manual",
            current_version=1,
        )
        .on_conflict_do_nothing(index_elements=[AutomationFlow.project_id, AutomationFlow.name])
        .returning(AutomationFlow.id)
    )
    if flow_id is None:
        return "exists"
    await conn.execute(
        insert(AutomationFlowVersion).values(
            flow_id=flow_id,
            version=1,
            definition=normalized.definition,
            node_types=normalized.node_types,
            note="seed 示範流程（#63）",
        )
    )
    return "created"


async def seed(
    database_url: str, admin: AdminSeed | None = None, demo_flow: DemoFlowSeed | None = None
) -> SeedResult:
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            organization_id = await _seed_organization(conn)
            department_id = await _seed_department(conn, organization_id)
            await _seed_roles(conn)
            await _seed_permissions(conn)
            await _seed_role_permissions(conn)
            await _seed_agents(conn)
            await _seed_alert_rules(conn)
            admin_outcome = "skipped"
            if admin is not None:
                admin_outcome = await _seed_admin(conn, admin, department_id)
            demo_outcome = "skipped"
            if demo_flow is not None:
                demo_outcome = await _seed_demo_flow(conn, demo_flow)
    finally:
        await engine.dispose()
    return SeedResult(admin=admin_outcome, demo_flow=demo_outcome)


_ADMIN_MESSAGES = {
    "created": "已建立初始 System Admin",
    "exists": "初始 System Admin 已存在（不覆寫密碼，只確認角色）",
    "skipped": (
        f"未設定 {ADMIN_EMAIL_ENV}／{ADMIN_PASSWORD_ENV}，略過建立初始 System Admin。"
        f"需要時設定這兩個環境變數後重跑 seed"
        f"（選填 {ADMIN_EMPLOYEE_NO_ENV}、{ADMIN_USERNAME_ENV}，預設都是 admin）"
    ),
}


_DEMO_FLOW_MESSAGES = {
    "created": "已建立示範自動化流程（草稿；IT Admin 在自動化中心啟用後才會推送到 n8n）",
    "exists": "示範自動化流程已存在（不覆寫）",
    "skipped": f"未設定 {DEMO_FLOW_PROJECT_ENV}，略過示範自動化流程",
    "project_missing": f"{DEMO_FLOW_PROJECT_ENV} 指定的 Project 不存在，略過示範自動化流程",
}


def main() -> int:
    try:
        settings = load_database_settings()
    except ConfigurationError as exc:
        print(f"seed 無法執行：{exc}", file=sys.stderr)
        return 2
    try:
        admin = admin_from_env(os.environ)
        demo_flow = demo_flow_from_env(os.environ)
    except SeedInputError as exc:
        print(f"seed 無法執行：{exc}", file=sys.stderr)
        return 2
    result = asyncio.run(seed(settings.database_url, admin, demo_flow))
    print(
        f"seed 完成：organization 1、部門 1、角色 {len(ROLES)}、權限碼 {len(PERMISSIONS)}、"
        f"Agent {len(AGENTS)}、告警規則 {len(ALERT_RULES)}",
    )
    print(_ADMIN_MESSAGES[result.admin])
    print(_DEMO_FLOW_MESSAGES[result.demo_flow])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
