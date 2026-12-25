"""所有 ORM model；Alembic 透過 `Base.metadata` 取得完整 schema。"""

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
