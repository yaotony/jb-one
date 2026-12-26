"""所有 ORM model；Alembic 透過 `Base.metadata` 取得完整 schema。"""

from app.models.ai import Agent, LlmCall
from app.models.application import (
    Application,
    AppRepository,
    AppRoleAssignment,
    AppVersion,
    Deployment,
)
from app.models.audit import AuditLog
from app.models.auth import RefreshToken
from app.models.base import Base
from app.models.code_service import CodeService, CodeServiceBuild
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
    "AppRepository",
    "AppRoleAssignment",
    "AppVersion",
    "Application",
    "Attachment",
    "AuditLog",
    "Base",
    "CodeService",
    "CodeServiceBuild",
    "Conversation",
    "Department",
    "Deployment",
    "LlmCall",
    "Message",
    "Organization",
    "Permission",
    "Project",
    "ProjectContext",
    "ProjectMember",
    "RefreshToken",
    "Role",
    "RolePermission",
    "Specification",
    "TaskEvent",
    "User",
    "UserRole",
]
