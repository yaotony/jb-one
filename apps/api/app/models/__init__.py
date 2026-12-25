"""匯入所有 model，讓 Alembic 看得到完整的 metadata。"""

from app.models.base import Base
from app.models.identity import (
    Department,
    Organization,
    Permission,
    Role,
    RolePermission,
    User,
    UserRole,
)
from app.models.project import Project

__all__ = [
    "Base",
    "Department",
    "Organization",
    "Permission",
    "Project",
    "Role",
    "RolePermission",
    "User",
    "UserRole",
]
