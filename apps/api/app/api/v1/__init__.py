"""`/api/v1` 業務 API（規格書 6.1 Base URL）。各模組 router 在這裡掛上。"""

from fastapi import APIRouter

from app.api.v1 import auth, departments, roles, users

router = APIRouter(prefix="/api/v1")
router.include_router(auth.router)
router.include_router(users.router)
router.include_router(departments.router)
router.include_router(roles.router)
