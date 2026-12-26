"""所有 ORM model；Alembic 透過 `Base.metadata` 取得完整 schema。"""

from app.models.ai import Agent, LlmCall
from app.models.audit import AuditLog
from app.models.auth import RefreshToken
from app.models.base import Base
from app.models.conversation import Attachment, Conversation, Message
from app.models.identity import (
    Department,
    Organization,
    Permission,
    Role,
    RolePermission,
    User,
    UserRole,
)
from app.models.incidents import AlertRule, Incident, IncidentEvent, Notification
from app.models.ops import BackupRun, OpsReport, OpsSetting, RemediationAction
from app.models.project import Project, ProjectMember
from app.models.task import (
    AgentExecution,
    AgentTask,
    ProjectContext,
    Specification,
    TaskEvent,
)

__all__ = [
    "Agent",
    "AgentExecution",
    "AgentTask",
    "AlertRule",
    "Attachment",
    "AuditLog",
    "BackupRun",
    "Base",
    "Conversation",
    "Department",
    "Incident",
    "IncidentEvent",
    "LlmCall",
    "Message",
    "Notification",
    "OpsReport",
    "OpsSetting",
    "Organization",
    "Permission",
    "Project",
    "ProjectContext",
    "ProjectMember",
    "RefreshToken",
    "RemediationAction",
    "Role",
    "RolePermission",
    "Specification",
    "TaskEvent",
    "User",
    "UserRole",
]
