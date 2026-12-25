"""`/api/v1` 業務 API（規格書 6.1 Base URL）。Phase 1 起在這裡掛各模組 router。"""

from fastapi import APIRouter

router = APIRouter(prefix="/api/v1")
