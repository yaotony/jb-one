"""所有 ORM model；Alembic 透過 `Base.metadata` 取得完整 schema。"""

from app.models.ai import Agent, LlmCall
from app.models.api_key import AppApiCall, AppApiKey
from app.models.application import (
    Application,
    AppRepository,
    AppRoleAssignment,
    AppSecret,
    AppVersion,
    Deployment,
    DeploymentObservation,
)
from app.models.audit import AuditLog
from app.models.auth import RefreshToken
from app.models.automation import (
    AutomationDeliveryState,
    AutomationFlow,
    AutomationFlowRun,
    AutomationFlowVersion,
    EventOutbox,
)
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
from app.models.incidents import (
    AlertRule,
    Incident,
    IncidentEvent,
    IncidentNotification,
    Notification,
)
from app.models.integration import ExternalConnection, ExternalConnectionProject
from app.models.knowledge import KnowledgeChunk, KnowledgeDocument
from app.models.notification import NotificationDelivery, NotificationPreference
from app.models.ops import BackupRun, OpsReport, OpsSetting, RemediationAction
from app.models.project import Project, ProjectMember
from app.models.qa import QaRun, TestCase, TestResult
from app.models.release import ReleaseApproval, ReleaseRequest
from app.models.security import SecurityException, SecurityFinding, SecuritySetting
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
    "AppApiCall",
    "AppApiKey",
    "AppRepository",
    "AppRoleAssignment",
    "AppSecret",
    "AppVersion",
    "Application",
    "Attachment",
    "AuditLog",
    "AutomationDeliveryState",
    "AutomationFlow",
    "AutomationFlowRun",
    "AutomationFlowVersion",
    "BackupRun",
    "Base",
    "CodeService",
    "CodeServiceBuild",
    "Conversation",
    "Department",
    "Deployment",
    "DeploymentObservation",
    "EventOutbox",
    "ExternalConnection",
    "ExternalConnectionProject",
    "Incident",
    "IncidentEvent",
    "IncidentNotification",
    "KnowledgeChunk",
    "KnowledgeDocument",
    "LlmCall",
    "Message",
    "Notification",
    "NotificationDelivery",
    "NotificationPreference",
    "OpsReport",
    "OpsSetting",
    "Organization",
    "Permission",
    "Project",
    "ProjectContext",
    "ProjectMember",
    "QaRun",
    "RefreshToken",
    "ReleaseApproval",
    "ReleaseRequest",
    "RemediationAction",
    "Role",
    "RolePermission",
    "SecurityException",
    "SecurityFinding",
    "SecuritySetting",
    "Specification",
    "TaskEvent",
    "TestCase",
    "TestResult",
    "User",
    "UserRole",
]
